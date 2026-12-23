"""Data loaders for experiment run results.

RunDataLoader centralizes loading of manifest JSON, timeseries Parquet,
and a workload's raw metrics Parquet for a single experiment run.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import pandas as pd
import structlog

if TYPE_CHECKING:
    import pyarrow as pa

logger = structlog.get_logger(__name__)


# gNMI prefix.target literals that gnmic emits as the `target` label on
# subscribe-mode series.  When the upstream exporter pipeline degrades
# (e.g. processors don't run, source tag is missing) the parquet row's
# `node` column ends up holding one of these literals instead of the
# canonical switch name.  These rows are still from the active fabric —
# only the attribution is lossy — so the node-filter must not treat
# them as stale-other-topology and silently drop them.
# See docs/site/contributing/design/telemetry.md#pfc-attribution-invariants, Defect 3.
# Each NOS's gNMI profile lists the targets its subscriptions use.
def _gnmi_prefix_targets() -> frozenset[str]:
    from fabricgym._infrastructure.fabric.nos_registry import default_nos_registry

    return default_nos_registry().all_prefix_targets()


# gnmic operational metrics use connection-target names (e.g. "leaf1-cdb")
# in their `target` label rather than the canonical node names produced by
# the strip-source-suffix processor. They must bypass the node_map filter
# so the Telemetry Health panel can read freshness from physical SONiC runs.
_GNMIC_OPERATIONAL_METRICS = frozenset({"gnmic_target_state"})


def _read_timeseries_parquet(path: Path) -> pd.DataFrame:
    """Read ``path`` with every string column as a pandas ``category``.

    A run's tens of millions of rows repeat a few dozen metric, node and
    interface names. As per-row strings they cost ~365 bytes a row and
    turn each metric-name filter into a Python loop over every row;
    dictionary-encoded, they cost a small integer code and the filters
    run once per distinct name. Group these columns with ``observed=True``
    or every category is grouped, rows or not.
    """
    import pyarrow as pa
    import pyarrow.parquet as pq

    schema = pq.read_schema(path)
    text = [
        f.name for f in schema if pa.types.is_string(f.type) or pa.types.is_large_string(f.type)
    ]
    return pq.read_table(path, read_dictionary=text).to_pandas()


# The tier each switch role sits at, for a topology artifact without tier values.
_ROLE_TIERS: dict[str, int] = {"leaf": 0, "rail": 0, "spine": 1, "super_spine": 2}


class RunDataLoader:
    """Load all data sources for a single experiment run.

    Expects a run directory containing:
    - manifest.json (required)
    - timeseries.parquet (optional, from telemetry export)
    - metrics.parquet (optional, the raw metrics frame a workload returned)

    Since: v1.0.0
    """

    def __init__(self, run_path: Path) -> None:
        self._run_path = Path(run_path)
        self._detached = False
        self._manifest_cache: Optional[dict] = None
        self._timeseries_cache: Optional[pd.DataFrame] = None
        self._raw_metrics_cache: Optional[pd.DataFrame] = None
        self._topology_artifact_cache: Optional[dict] = None
        self._topology_artifact_loaded = False
        self._timeseries_loaded = False
        self._raw_metrics_loaded = False

    @classmethod
    def from_manifest(cls, manifest: dict, run_path: Optional[Path] = None) -> "RunDataLoader":
        """Create a loader from a pre-loaded manifest dict.

        Without `run_path` the loader is detached: it reads no files, so
        timeseries, metrics, OTel tables and artifacts all read as absent,
        never from the working directory.
        """
        loader = cls(run_path or Path("."))
        loader._detached = run_path is None
        loader._manifest_cache = manifest
        return loader

    # ------------------------------------------------------------------
    # Core data accessors
    # ------------------------------------------------------------------

    def manifest(self) -> dict:
        """Load and cache manifest.json."""
        if self._manifest_cache is None:
            manifest_path = self._run_path / "manifest.json"
            if not manifest_path.exists():
                raise FileNotFoundError(f"No manifest.json found at {manifest_path}")
            self._manifest_cache = json.loads(manifest_path.read_text())
        return self._manifest_cache

    def sweep_results(self) -> list[dict]:
        """Extract sweep_results from manifest metrics."""
        metrics: dict = self.manifest().get("metrics", {})
        results: list[dict] = metrics.get("sweep_results", [])
        return results

    def fct_samples(self) -> list[float]:
        """Extract FCT samples from manifest metrics."""
        metrics: dict = self.manifest().get("metrics", {})
        samples: list[float] = metrics.get("fct_samples", [])
        return samples

    def workload_time_range(self) -> Optional[tuple[datetime, datetime]]:
        """Precise workload start/end from ``manifest.timing``.

        Recorded by the orchestrator immediately before and after
        ``workload_runner.run()`` (``application/orchestrator.py``), so
        these are the actual workload boundaries — distinct from the
        ``telemetry_timing.prometheus_*_ms`` query range, which is
        ``workload ± 30s`` because the exporter pads at query time.

        Returns ``None`` for legacy manifests without a ``timing`` block.
        """
        timing = self.manifest().get("timing")
        if not timing:
            return None
        start_iso = timing.get("start_time")
        end_iso = timing.get("end_time")
        if not start_iso or not end_iso:
            return None
        try:
            start_dt = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
            end_dt = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None
        if start_dt.tzinfo is None:
            start_dt = start_dt.replace(tzinfo=timezone.utc)
        if end_dt.tzinfo is None:
            end_dt = end_dt.replace(tzinfo=timezone.utc)
        return (start_dt, end_dt)

    def timeseries(self) -> Optional[pd.DataFrame]:
        """Load timeseries.parquet (Prometheus metrics export).

        Schema: metric (str), timestamp (int64 ms), value (float64),
                node (str), interface (str)

        Rows outside the precise workload window (see
        ``workload_time_range``) are dropped. The on-disk parquet covers
        ``workload ± 30s`` because the exporter pads its Prometheus
        query, but those padding regions are problematic when runs are
        back-to-back — the trailing buffer of run N and the leading
        buffer of run N+1 can both pull cross-run samples that pollute
        every ``prepare_*`` function downstream.
        """
        if not self._timeseries_loaded:
            self._timeseries_loaded = True
            ts_path = self._run_path / "timeseries.parquet"
            if not self._detached and ts_path.exists():
                df = _read_timeseries_parquet(ts_path)

                workload_range = self.workload_time_range()
                if workload_range and "timestamp" in df.columns:
                    start_dt, end_dt = workload_range
                    start_ms = int(start_dt.timestamp() * 1000)
                    end_ms = int(end_dt.timestamp() * 1000)
                    before = len(df)
                    df = df[(df["timestamp"] >= start_ms) & (df["timestamp"] <= end_ms)].copy()
                    trimmed = before - len(df)
                    if trimmed > 0:
                        logger.info(
                            "trimmed_timeseries_to_workload_window",
                            workload_start_ms=start_ms,
                            workload_stop_ms=end_ms,
                            rows_dropped=trimmed,
                            rows_remaining=len(df),
                        )

                # Filter to known nodes if node_map is available in the manifest.
                # This excludes stale metrics from other topologies that were
                # still active in Prometheus during the export window.
                # node_map is control_address -> logical_name; different exporters
                # label rows by either side (an address-keyed exporter uses control_address,
                # gnmic uses the logical name), so accept both.
                #
                # Empty node and gNMI prefix.target literals (COUNTERS_DB,
                # OC-YANG, ...) are also accepted: they're degraded labels
                # from the active fabric (e.g. when gnmic's strip-source
                # processor didn't run on a row), not stale-other-topology
                # noise.  Dropping them silently hides PFC and other
                # subscribe-mode metrics from the report.
                node_map = self.manifest().get("topology", {}).get("node_map")
                if node_map and "node" in df.columns:
                    known_nodes = set(node_map.keys()) | set(node_map.values())
                    prefix_targets = _gnmi_prefix_targets()
                    keep_mask = (
                        df["node"].isin(known_nodes)
                        | (df["node"] == "")
                        | df["node"].isin(prefix_targets)
                        | df["metric"].isin(_GNMIC_OPERATIONAL_METRICS)
                    )
                    before = len(df)
                    rescued_prefix_target = int(df["node"].isin(prefix_targets).sum())
                    rescued_gnmic_op = int(df["metric"].isin(_GNMIC_OPERATIONAL_METRICS).sum())
                    df = df[keep_mask].copy()
                    dropped = before - len(df)
                    if dropped > 0 or rescued_prefix_target > 0 or rescued_gnmic_op > 0:
                        logger.info(
                            "filtered_timeseries_to_known_nodes",
                            known=len(known_nodes),
                            dropped=dropped,
                            rescued_prefix_target_rows=rescued_prefix_target,
                            rescued_gnmic_op_rows=rescued_gnmic_op,
                            remaining=len(df),
                        )

                self._timeseries_cache = df
                logger.debug(
                    "loaded timeseries",
                    path=str(ts_path),
                    rows=len(self._timeseries_cache),
                )
            else:
                logger.debug("no timeseries.parquet found", path=str(ts_path))
        return self._timeseries_cache

    def raw_metrics(self) -> Optional[pd.DataFrame]:
        """Load metrics.parquet, the raw metrics frame the run's workload returned.

        The frame is the workload's own; a workload that exported OpenTelemetry
        metrics this way wrote timestamp, host (str), metric (str), series (str)
        and value (float64). ``None`` when the run has no such file.
        """
        if not self._raw_metrics_loaded:
            self._raw_metrics_loaded = True
            metrics_path = self._run_path / "metrics.parquet"
            if not self._detached and metrics_path.exists():
                self._raw_metrics_cache = pd.read_parquet(metrics_path)
                logger.debug(
                    "loaded raw metrics",
                    path=str(metrics_path),
                    rows=len(self._raw_metrics_cache),
                )
            else:
                logger.debug("no metrics.parquet found", path=str(metrics_path))
        return self._raw_metrics_cache

    def otel(self, table: str) -> "pa.Table":
        """One run-directory OTel table (https://keysight.github.io/fabricgym/contributing/design/otel-collection.html#seam).

        Empty, correctly typed table when the run has none."""
        from fabricgym._infrastructure.telemetry.otel.reader import read_otel_table

        if self._detached:
            from fabricgym._infrastructure.telemetry.otel.schema import arrow_schema

            return arrow_schema(table).empty_table()
        return read_otel_table(self._run_path, table)

    # ------------------------------------------------------------------
    # Metadata accessors
    # ------------------------------------------------------------------

    def time_range(self) -> Optional[tuple[datetime, datetime]]:
        """Get experiment time range from telemetry_timing in manifest.

        Returns (start, end) as UTC datetimes, or None if timing data unavailable.
        """
        timing = self.manifest().get("telemetry_timing")
        if not timing:
            return None

        start_ms = timing.get("prometheus_start_ms")
        stop_ms = timing.get("prometheus_stop_ms")
        if start_ms is None or stop_ms is None:
            return None

        return (
            datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc),
            datetime.fromtimestamp(stop_ms / 1000, tz=timezone.utc),
        )

    def topology_base_name(self) -> str:
        """Get the raw topology name from manifest (never overridden)."""
        topo: dict = self.manifest().get("topology", {})
        name: str = topo.get("name", "unknown")
        return name

    def topology_name(self) -> str:
        """Get topology display name (may be overridden for disambiguation)."""
        override: Optional[str] = getattr(self, "_topology_name_override", None)
        if override:
            return override
        return self.topology_base_name()

    def topology_type(self) -> str:
        """Get topology type from manifest."""
        topo: dict = self.manifest().get("topology", {})
        ttype: str = topo.get("type", "unknown")
        return ttype

    def measured_bandwidth_gbps(self) -> Optional[float]:
        """Get measured fabric bandwidth from manifest topology section."""
        topo: dict = self.manifest().get("topology", {})
        bw: Optional[float] = topo.get("measured_bandwidth_gbps")
        return bw

    def per_link_utilization(self) -> Optional[dict[str, float]]:
        """Get per-link utilization from manifest metrics, if available."""
        metrics: dict = self.manifest().get("metrics", {})
        util: Optional[dict[str, float]] = metrics.get("per_link_utilization")
        return util

    def topology_artifact(self) -> Optional[dict]:
        """Load and cache the per-run topology.json sibling artifact.

        Returns the parsed JSON dict (with ``nodes`` and ``links`` keys), or
        None when the manifest carries no ``topology_artifact`` pointer or the
        file is missing/unparseable.
        """
        if self._topology_artifact_loaded:
            return self._topology_artifact_cache
        self._topology_artifact_loaded = True

        artifact_name = self.manifest().get("topology", {}).get("topology_artifact")
        if not artifact_name or self._detached:
            return None
        artifact_path = self._run_path / artifact_name
        if not artifact_path.exists():
            logger.warning("topology artifact missing: %s", artifact_path)
            return None
        try:
            self._topology_artifact_cache = json.loads(artifact_path.read_text())
        except (OSError, json.JSONDecodeError) as e:
            logger.warning("failed to parse topology artifact %s: %s", artifact_path, e)
            return None
        return self._topology_artifact_cache

    def topology_links(self) -> list[dict]:
        """Return the raw link list from topology.json.

        Each dict has ``src_node``, ``src_port``, ``dst_node``, ``dst_port``.
        Returns [] when no topology artifact is available.
        """
        artifact = self.topology_artifact()
        if artifact is None:
            return []
        links: list[dict] = artifact.get("links") or []
        return links

    def host_count(self) -> Optional[int]:
        """Number of host-role endpoints from the topology artifact.

        Returns None when no artifact is available — callers must surface
        that explicitly (e.g. NaN-valued derived columns), not guess.
        """
        artifact = self.topology_artifact()
        if artifact is None:
            return None
        nodes: list[dict] = artifact.get("nodes") or []
        return sum(1 for n in nodes if n.get("role") == "host")

    def tier_count(self) -> Optional[int]:
        """Number of switch tiers in the fabric: 1 for flat, 2 for leaf-spine, 3 with super-spines.

        Counts the distinct ``tier`` values of the topology artifact's switch
        nodes; when they carry none, each switch role stands for its tier
        (leaf and rail 0, spine 1, super_spine 2). None when the artifact is
        unavailable or lists no switches.
        """
        artifact = self.topology_artifact()
        if artifact is None:
            return None
        nodes: list[dict] = artifact.get("nodes") or []
        switches = [n for n in nodes if n.get("role") not in (None, "host")]
        if not switches:
            return None
        tiers = {n.get("tier") for n in switches if n.get("tier") is not None}
        if tiers:
            return len(tiers)
        return len({_ROLE_TIERS.get(n["role"], n["role"]) for n in switches})

    def is_single_tier(self) -> Optional[bool]:
        """Whether the fabric has a single switch tier (no leaf->spine uplinks).

        True for flat/single-tier fabrics, False for multi-tier (Clos), and
        None when the topology artifact is unavailable (cannot determine).
        ``tier_count()`` equal to 1.
        """
        count = self.tier_count()
        return None if count is None else count == 1

    def plugin_artifact_paths(self, namespace: str) -> list[dict]:
        """Return the trial list from ``manifest.artifacts.plugins[namespace]``.

        Each trial dict is ``{"tag": str, "files": {kind: relative_path}}``.
        Falls back to globbing ``artifacts/<tag>_<kind>.csv`` when the manifest
        block is absent (Phase 1 / pre-declaration runs). Returns ``[]`` when
        no artifacts are present.

        The CSV format is plugin-defined; the loader only hands back paths.
        """
        # Manifest-declared block takes precedence.
        plugin_block = self.manifest().get("artifacts", {}).get("plugins", {}).get(namespace)
        if plugin_block is not None:
            trials = plugin_block.get("trials", []) or []
            return [t for t in trials if t.get("tag")]

        # Fallback: if some *other* plugin namespace is declared in the
        # manifest, this namespace's data isn't present.
        plugins_section = self.manifest().get("artifacts", {}).get("plugins")
        if plugins_section is not None:
            return []

        # Fallback: discover via globbing. Namespace is informational here —
        # the glob walks every `<tag>_<kind>.csv` in artifacts/.
        artifacts_dir = self._run_path / "artifacts"
        if self._detached or not artifacts_dir.exists():
            return []

        by_tag: dict[str, dict[str, str]] = {}
        for path in artifacts_dir.glob("*.csv"):
            stem = path.stem
            if "_" not in stem:
                continue
            tag, kind = stem.rsplit("_", 1)
            by_tag.setdefault(tag, {})[kind] = f"artifacts/{path.name}"

        return [{"tag": tag, "files": files} for tag, files in sorted(by_tag.items())]

    @property
    def run_path(self) -> Path:
        """Run directory every file is read from; artifact paths in the
        manifest are relative to it. ``Path(".")`` for a loader built by
        ``from_manifest`` without one, which has no run directory: the loader
        itself then reads no files, and a builder should not either."""
        return self._run_path
