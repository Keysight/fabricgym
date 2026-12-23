"""
Timeseries exporter for Prometheus metrics to Parquet format.

Exports metrics from Prometheus to columnar Parquet format for efficient
offline analysis with pandas/polars.

Replaces: scripts/export_timeseries.py
"""

import time
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import structlog
from pydantic import BaseModel

if TYPE_CHECKING:
    import pandas as pd

from fabricgym._domain.telemetry_metrics import METRIC_NAMES
from fabricgym._infrastructure.telemetry.prometheus import (
    RUN_WINDOW_BUFFER_MS,
    PrometheusClient,
    PrometheusError,
    RangeResult,
    get_run_timerange,
)

logger = structlog.get_logger(__name__)

# The reset-on-read buffer watermarks: each sample is the peak of the switch's
# watermark poll interval before it (docs/site/contributing/design/telemetry.md#final-watermark-window), so the
# interval covering the workload's end is published up to one interval after
# it. These are queried `telemetry.watermark_poll_interval_s` (plus the margin
# below) past the workload's end instead of the run's usual 30 s buffer.
WATERMARK_METRICS = frozenset(
    {"fabricgym_queue_watermark_bytes", "fabricgym_queue_shared_watermark_bytes"}
)

# Time for a published watermark to reach Prometheus: the flex-counter write,
# gnmic's on-change delivery and one 1 s scrape.
WATERMARK_PUBLISH_MARGIN_MS = 5_000


def _now_ms() -> int:
    return int(time.time() * 1000)


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


# gnmic gNMI switch telemetry (from gnmi_exporter polling or gnmic subscribe):
# the polling exporter's gnmi_interface_* names, every name in core's
# fabricgym_* vocabulary (METRIC_NAMES; each NOS's gNMI builder renames its own
# counters onto it), the OpenConfig QoS queue counters of core's generic
# builder, and gnmic's own target state.
GNMIC_METRICS = [
    "gnmi_interface_in_octets",
    "gnmi_interface_out_octets",
    "gnmi_interface_in_pkts",
    "gnmi_interface_out_pkts",
    "gnmi_interface_in_unicast_pkts",
    "gnmi_interface_out_unicast_pkts",
    "gnmi_interface_in_broadcast_pkts",
    "gnmi_interface_out_broadcast_pkts",
    "gnmi_interface_in_multicast_pkts",
    "gnmi_interface_out_multicast_pkts",
    "gnmi_interface_in_discards",
    "gnmi_interface_out_discards",
    "gnmi_interface_in_errors",
    "gnmi_interface_out_errors",
    *METRIC_NAMES,
    # QoS queue counters (physical switches)
    "qos_interfaces_interface_output_queues_queue_state_transmit_pkts",
    "qos_interfaces_interface_output_queues_queue_state_transmit_octets",
    "qos_interfaces_interface_output_queues_queue_state_dropped_pkts",
    # Operational metric exposed by gnmic when outputs.prom.enable-metrics
    # is set. 0=down, 1=up, labeled with target name. Used by the report's
    # Telemetry Health panel to flag freshness gaps during the run window.
    "gnmic_target_state",
]

# Valid label dimensions are metric-specific for the fabricgym_* families:
# iface counters are interface-only, PFC counters add `priority`, queue
# counters add `queue`. A gNMI builder that batches one switch object's whole
# counter set into a single gnmic event (SONiC's does, one event per port's
# counter hash) gives that event one shared tag map
# (docs/site/contributing/design/telemetry.md#pfc-attribution-invariants), so the `priority` it extracts
# for the PFC counters bleeds onto the iface/queue counters in the same event —
# fanning each iface octet series across priority 0-7 with identical values. We
# trust the metric family, not the bled tag. This is harmless for a profile
# that does not batch per object. Derived from GNMIC_METRICS so the
# sets track the metric list; the now-identical fanned-out rows are then
# dropped as duplicates.
# Other metric families (fabric, gnmi_*, qos_*) are left untouched.
_IFACE_METRICS = frozenset(m for m in GNMIC_METRICS if m.startswith("fabricgym_iface_"))
_PFC_METRICS = frozenset(m for m in GNMIC_METRICS if m.startswith("fabricgym_pfc_"))
_QUEUE_METRICS = frozenset(m for m in GNMIC_METRICS if m.startswith("fabricgym_queue_"))


# gNMI prefix.target literals that gnmic emits as the `target` label on
# subscribe-mode series; they are not device names and must not be used
# as the `node` column in parquet. See
# docs/site/contributing/design/telemetry.md#pfc-attribution-invariants, Defect 2.
# Each NOS's gNMI profile lists the targets its subscriptions use.
def _gnmi_prefix_targets() -> frozenset[str]:
    from fabricgym._infrastructure.fabric.nos_registry import default_nos_registry

    return default_nos_registry().all_prefix_targets()


def _extract_node(metric_labels: dict[str, str]) -> str:
    """Resolve the canonical device/switch name from a metric's labels.

    Order:
    1. Explicit ``node`` label (set by some exporters).
    2. ``target`` label, only if it's not a gNMI prefix.target literal
       (legacy polling mode emits ``target=<switch>``).
    3. ``source`` label, set by gnmic and stripped of the synthetic
       ``-<oc|cdb>`` suffix by the strip-source-suffix processor.
    4. ``port_name`` label (last-resort).
    """
    node = metric_labels.get("node")
    if node:
        return node
    target = metric_labels.get("target", "")
    if target and target not in _gnmi_prefix_targets():
        return target
    source = metric_labels.get("source")
    if source:
        return source
    return metric_labels.get("port_name", "")


class ExportError(Exception):
    """Export operation failed."""

    pass


class ExportResult(BaseModel):
    """Result of an export operation."""

    output_path: Path
    rows_exported: int
    metrics_exported: int
    file_size_bytes: int
    duration_seconds: float

    model_config = {"arbitrary_types_allowed": True}


class TimeseriesExporter:
    """
    Export Prometheus metrics to Parquet format.

    Example:
        >>> exporter = TimeseriesExporter()
        >>> result = exporter.export_experiment(metrics=GNMIC_METRICS)
        >>> print(f"Exported {result.rows_exported} rows to {result.output_path}")

        >>> # Custom output path
        >>> result = exporter.export_experiment(
        ...     output_path=Path("/tmp/metrics.parquet"), metrics=GNMIC_METRICS
        ... )
    """

    def __init__(
        self,
        prometheus_url: str = "http://localhost:9090",
        step: str = "1s",
        watermark_poll_interval_s: Optional[float] = None,
    ):
        """
        Initialize exporter.

        Args:
            prometheus_url: Prometheus server URL
            step: Query resolution step (e.g., "1s", "15s")
            watermark_poll_interval_s: The switches' watermark poll interval
                (default: ``telemetry.watermark_poll_interval_s``)
        """
        if watermark_poll_interval_s is None:
            from fabricgym._config.settings import get_settings

            watermark_poll_interval_s = get_settings().telemetry.watermark_poll_interval_s
        self.client = PrometheusClient(url=prometheus_url)
        self.step = step
        self.watermark_poll_interval_s = watermark_poll_interval_s

    def export_experiment(
        self,
        run_path: Optional[Path] = None,
        output_path: Optional[Path] = None,
        *,
        metrics: Sequence[str],
    ) -> ExportResult:
        """
        Export metrics for a run.

        Args:
            run_path: Specific run path (default: latest run)
            output_path: Output parquet file (default: <run_path>/timeseries.parquet)
            metrics: The metrics to export: the union of the run's started
                telemetry sources' catalogs, which the caller knows.

        Returns:
            ExportResult with export details

        Raises:
            ExportError: If export fails
        """
        start_time = time.time()

        # Get time range
        try:
            start_ms, end_ms, _ = get_run_timerange(run_path)
        except ValueError as e:
            raise ExportError(f"Failed to get time range: {e}") from e

        # Determine output path
        if output_path is None:
            if run_path:
                output_path = run_path / "timeseries.parquet"
            else:
                from fabricgym._results import ResultManager

                manager = ResultManager()
                run = manager.get_latest_run()
                if run:
                    output_path = run.path / "timeseries.parquet"
                else:
                    raise ExportError("No run found")

        output_path.parent.mkdir(parents=True, exist_ok=True)

        metrics = list(metrics)
        watermark_end_ms = self._await_final_watermark_window(metrics, end_ms)

        logger.info(
            "exporting_metrics",
            start_ms=start_ms,
            end_ms=end_ms,
            metrics_count=len(metrics),
            output=str(output_path),
        )

        # Stream one metric at a time: query → flatten → write a row group →
        # discard. Holding the whole run in memory (query results + a list of
        # per-point dicts + the full DataFrame, simultaneously) OOM-killed the
        # exporter on long runs — a 59-minute window at 1s step with 384
        # series per queue metric is ~26M rows. Peak memory is now bounded by
        # the largest single metric. Metrics are written in sorted order so
        # the file matches the old globally-sorted layout.
        try:
            rows, metrics_exported = self._stream_to_parquet(
                self._query_metrics(metrics, start_ms, end_ms, watermark_end_ms), output_path
            )
        except ExportError:
            raise
        except Exception as e:
            raise ExportError(f"Failed to write Parquet: {e}") from e

        duration = time.time() - start_time
        file_size = output_path.stat().st_size

        logger.info(
            "export_complete",
            rows=rows,
            metrics=metrics_exported,
            file_size_mb=file_size / (1024 * 1024),
            duration_seconds=duration,
        )

        return ExportResult(
            output_path=output_path,
            rows_exported=rows,
            metrics_exported=metrics_exported,
            file_size_bytes=file_size,
            duration_seconds=duration,
        )

    def _await_final_watermark_window(self, metrics: list[str], end_ms: int) -> int:
        """Return where the watermark metrics' query ends, first waiting for it if needed.

        The end is one watermark poll interval (plus the publish margin) past
        the workload's end, so the interval covering the end is in the export,
        and never before the run's usual end. When that instant is still
        ahead and a switch reports a watermark, sleep until it: the run takes
        up to one interval longer, but only on switches that expose the
        counter. A run whose export has no watermark metric, or whose
        switches report none, does not wait. A failed probe fails the export
        rather than exporting without the final interval.
        """
        workload_end_ms = end_ms - RUN_WINDOW_BUFFER_MS
        watermarks = sorted(WATERMARK_METRICS.intersection(metrics))
        if not watermarks or self.watermark_poll_interval_s <= 0:
            return end_ms
        watermark_end_ms = max(
            end_ms,
            workload_end_ms
            + int(self.watermark_poll_interval_s * 1000)
            + WATERMARK_PUBLISH_MARGIN_MS,
        )
        wait_ms = watermark_end_ms - _now_ms()
        if wait_ms <= 0:
            return watermark_end_ms
        selector = "|".join(watermarks)
        try:
            reported = self.client.query_instant(
                f'group by (__name__) ({{__name__=~"{selector}"}})', time_ms=workload_end_ms
            )
        except PrometheusError as e:
            raise ExportError(
                f"Failed to check whether the switches report a buffer watermark: {e}"
            ) from e
        if reported:
            logger.info(
                "waiting_for_final_watermark_window",
                seconds=round(wait_ms / 1000, 1),
                watermark_poll_interval_s=self.watermark_poll_interval_s,
            )
            _sleep(wait_ms / 1000)
        return watermark_end_ms

    def _query_metrics(
        self,
        metrics: list[str],
        start_ms: int,
        end_ms: int,
        watermark_end_ms: Optional[int] = None,
    ) -> "Iterator[tuple[str, list[RangeResult]]]":
        """Lazily query metrics one at a time, in sorted order.

        Sorted metric order keeps the streamed file layout identical to the
        old globally-sorted single-DataFrame write. Query failures are
        logged and skipped, matching prior behavior. The watermark metrics
        end at ``watermark_end_ms`` when given (``_await_final_watermark_window``).
        """
        for metric_name in sorted(metrics):
            metric_end_ms = (
                watermark_end_ms
                if watermark_end_ms is not None and metric_name in WATERMARK_METRICS
                else end_ms
            )
            try:
                results = self.client.query_range(
                    metric_name, start_ms=start_ms, end_ms=metric_end_ms, step=self.step
                )
            except PrometheusError as e:
                logger.warning("metric_query_failed", metric=metric_name, error=str(e))
                continue
            if results:
                logger.debug("metric_queried", metric=metric_name, series_count=len(results))
                yield metric_name, results

    def _stream_to_parquet(
        self,
        metric_results: "Iterable[tuple[str, list[RangeResult]]]",
        output_path: Path,
    ) -> tuple[int, int]:
        """Write metrics one at a time as parquet row groups.

        Returns (rows_written, metrics_written). Raises ExportError when no
        metric yields any data. Memory is bounded by the largest single
        metric; the full run is never resident.
        """
        try:
            import pyarrow as pa
            import pyarrow.parquet as pq
        except ImportError as e:
            raise ExportError(
                "pandas/pyarrow required for Parquet export. Install with: uv add pandas pyarrow"
            ) from e

        schema = pa.schema(
            [
                pa.field("metric", pa.string()),
                pa.field("timestamp", pa.int64()),
                pa.field("value", pa.float64()),
                pa.field("node", pa.string()),
                pa.field("interface", pa.string()),
                pa.field("qdisc", pa.string()),
                pa.field("priority", pa.string()),
                pa.field("queue", pa.string()),
            ]
        )

        # Write to Parquet atomically (temp + rename) so SIGKILL/disk-full
        # mid-write leaves the prior file untouched instead of producing a
        # truncated parquet that loaders would treat as valid.
        from fabricgym._utils.atomic import atomic_path

        total_rows = 0
        metrics_written = 0
        with atomic_path(output_path) as tmp:
            writer: Optional[pq.ParquetWriter] = None
            try:
                for metric_name, results in metric_results:
                    df = self._metric_frame(metric_name, results)
                    if df.empty:
                        continue

                    table = pa.Table.from_pandas(df, schema=schema, preserve_index=False)
                    if writer is None:
                        # Use the first table's schema (not the bare arrow
                        # schema): from_pandas attaches pandas dtype metadata,
                        # so read_parquet restores `string` columns exactly as
                        # the old single-DataFrame write did.
                        writer = pq.ParquetWriter(tmp, table.schema, compression="snappy")
                    writer.write_table(table)
                    total_rows += len(df)
                    metrics_written += 1
            finally:
                if writer is not None:
                    writer.close()

            if writer is None:
                raise ExportError("No metrics data retrieved from Prometheus")

        return total_rows, metrics_written

    def _metric_frame(self, metric_name: str, results: list[RangeResult]) -> "pd.DataFrame":
        """Flatten one metric's range results into a typed DataFrame.

        Array-based flattening — per-point Python dicts for a 26M-point run
        were several GB on their own.
        """
        import numpy as np
        import pandas as pd

        frames = []
        for result in results:
            metric_labels = result.metric
            n = len(result.values)
            if n == 0:
                continue

            # Extract label dimensions
            node = _extract_node(metric_labels)
            interface = metric_labels.get("interface") or metric_labels.get("front_panel_port", "")
            qdisc = metric_labels.get("qdisc", "")
            # Per fabricgym_* family, trust the metric — not gnmic's
            # bled tag (see family sets above): PFC counters keep `priority`
            # (the 0–7 traffic class that was paused), queue counters keep
            # `queue` (the 0..N index separating per-queue series), and iface
            # counters carry neither. `qdisc` (Linux tc) is orthogonal and
            # always preserved. All non-fabricgym families keep their native
            # priority/queue labels.
            if metric_name in _PFC_METRICS:
                priority = metric_labels.get("priority", "")
                queue = ""
            elif metric_name in _QUEUE_METRICS:
                priority = ""
                queue = metric_labels.get("queue", "")
            elif metric_name in _IFACE_METRICS:
                priority = ""
                queue = ""
            else:
                priority = metric_labels.get("priority", "")
                queue = metric_labels.get("queue", "")

            timestamps = np.fromiter(
                (int(float(t) * 1000) for t, _ in result.values), dtype="int64", count=n
            )
            values = np.fromiter((float(v) for _, v in result.values), dtype="float64", count=n)

            frames.append(
                pd.DataFrame(
                    {
                        "metric": pd.array([metric_name] * n, dtype="string"),
                        "timestamp": timestamps,
                        "value": values,
                        "node": pd.array([node] * n, dtype="string"),
                        "interface": pd.array([interface] * n, dtype="string"),
                        "qdisc": pd.array([qdisc] * n, dtype="string"),
                        "priority": pd.array([priority] * n, dtype="string"),
                        "queue": pd.array([queue] * n, dtype="string"),
                    }
                )
            )

        if not frames:
            return pd.DataFrame()

        df = pd.concat(frames, ignore_index=True)

        # Collapse rows made byte-identical by the label-scoping above —
        # chiefly the priority-fanned iface duplicates from gnmic's
        # shared-event-tag bleed. Full-row dedup (incl. value) is lossless: it
        # only drops rows identical in every captured column, so a metric whose
        # series differ by an uncaptured label (e.g. frame-length buckets) keeps
        # its value-distinct rows. Duplicates only ever occur within a metric,
        # so per-metric dedup is equivalent to the old global pass.
        df = df.drop_duplicates()

        # Sort for better compression (metric is constant within the frame)
        return df.sort_values(["node", "interface", "timestamp"])


def export_metrics(
    metrics: Sequence[str],
    run_path: Optional[Path] = None,
    output_path: Optional[Path] = None,
    prometheus_url: str = "http://localhost:9090",
    step: str = "1s",
) -> ExportResult:
    """
    Convenience function to export metrics for a run.

    Args:
        metrics: The metrics to export
        run_path: Specific run path (optional)
        output_path: Output file path (optional)
        prometheus_url: Prometheus server URL
        step: Query resolution step

    Returns:
        ExportResult with export details
    """
    exporter = TimeseriesExporter(prometheus_url=prometheus_url, step=step)
    return exporter.export_experiment(run_path=run_path, output_path=output_path, metrics=metrics)
