"""Panel discovery, eligibility and execution
(docs/site/contributing/design/runs-workspace.md#panels).

A panel appears for a run when the run holds its required tables and metric
names. That is decided from data, not ``tags.workload``, because a live run
has no manifest yet. Panel failures come back as data (``PanelOutcome``) and
never raise, so one broken panel costs only its own card."""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from pathlib import Path

import pandas as pd

from fabricgym._domain.panels import Panel
from fabricgym._domain.visualization import ChartSpec, TableSpec
from fabricgym._reporting.render.chart_renderer import ChartRenderError, render_chart
from fabricgym._reporting.workspace.catalog import RunEntry
from fabricgym._reporting.workspace.query import ParamValue, QueryError, QueryService
from fabricgym._reporting.workspace.workspace import needs_for_tables
from fabricgym._utils.plugin_namespaces import ProblemSink, registration_allowed

logger = logging.getLogger(__name__)

PANELS_GROUP = "fabricgym.panels"
CORE_TAB_ORDER = ("GPU", "RDMA", "QP", "NVLink", "CPU")
TRAILING_TABS = ("Logs", "Traces")

PROBE_SQL = """
SELECT run_id, groupUniqArray(MetricName) AS metrics
FROM (
    SELECT run_id, MetricName FROM otel.otel_metrics_gauge
    UNION ALL SELECT run_id, MetricName FROM otel.otel_metrics_sum
    UNION ALL SELECT run_id, MetricName FROM otel.otel_metrics_histogram
    UNION ALL SELECT run_id, MetricName FROM otel.otel_metrics_exponential_histogram
    UNION ALL SELECT run_id, MetricName FROM otel.otel_metrics_summary
)
WHERE has({run_ids:Array(String)}, run_id)
GROUP BY run_id
"""
# The window is first to latest OTel datapoint of any signal: logs and spans can
# fall outside the metric span. A table a run lacks is an empty table, so the
# union is safe.
WINDOW_SQL = """
SELECT run_id, toUnixTimestamp64Milli(min(t)) AS start_ms, toUnixTimestamp64Milli(max(t)) AS end_ms
FROM (
    SELECT run_id, TimeUnix AS t FROM otel.otel_metrics_gauge
    UNION ALL SELECT run_id, TimeUnix AS t FROM otel.otel_metrics_sum
    UNION ALL SELECT run_id, TimeUnix AS t FROM otel.otel_metrics_histogram
    UNION ALL SELECT run_id, TimeUnix AS t FROM otel.otel_metrics_exponential_histogram
    UNION ALL SELECT run_id, TimeUnix AS t FROM otel.otel_metrics_summary
    UNION ALL SELECT run_id, Timestamp AS t FROM otel.otel_logs
    UNION ALL SELECT run_id, Timestamp AS t FROM otel.otel_traces
)
WHERE has({run_ids:Array(String)}, run_id)
GROUP BY run_id
"""
WINDOW_FALLBACK_SQL = """
SELECT run_id, toUnixTimestamp64Milli(started) AS start_ms, toUnixTimestamp64Milli(ended) AS end_ms
FROM run.runs WHERE has({run_ids:Array(String)}, run_id)
"""

_RESERVED_PARAMS = frozenset({"run_ids", "start_ms", "end_ms", "bucket"})


class DuplicatePanelError(ValueError):
    pass


class PanelRegistry:
    """The panels known to a process, in registration order.

    Plugins publish panels through the ``fabricgym.panels`` entry-point
    group; [`discover_panels`][fabricgym.reporting.discover_panels] fills a
    registry from it. Ids are unique within a registry.

    Since: v1.0.0
    """

    def __init__(self) -> None:
        self._panels: dict[str, Panel] = {}

    def register(self, panel: Panel) -> None:
        """Add ``panel``.

        Args:
            panel: The panel to register.

        Raises:
            ValueError: A panel with the same id is already registered.
        """
        if panel.id in self._panels:
            raise DuplicatePanelError(f"panel {panel.id!r} is already registered")
        self._panels[panel.id] = panel

    def get(self, panel_id: str) -> Panel:
        """The panel registered under ``panel_id``.

        Args:
            panel_id: The panel's id.

        Raises:
            KeyError: No panel has that id.
        """
        try:
            return self._panels[panel_id]
        except KeyError:
            raise KeyError(f"unknown panel {panel_id!r}") from None

    def names(self) -> list[str]:
        """The registered panel ids, sorted.

        Since: v1.0.0
        """
        return sorted(self._panels)

    def all(self) -> list[Panel]:
        """Every registered panel, in registration order."""
        return list(self._panels.values())


default_panel_registry = PanelRegistry()


def discover_panels(
    registry: PanelRegistry = default_panel_registry,
    problems: ProblemSink | None = None,
) -> PanelRegistry:
    """Register every installed panel and return the registry.

    Panels come from the ``fabricgym.panels`` entry-point group. A package
    whose entry point fails to load, publishes something that is not a
    ``Panel``, or repeats an id is logged as a warning and skipped, so one
    broken plugin never costs the others. Calling it again adds nothing.

    Args:
        registry: The registry to fill. Defaults to the process-wide one.
        problems: Told ``(entry_point, reason)`` for each entry point skipped.

    Returns:
        ``registry``, so ``discover_panels(PanelRegistry())`` reads as a
        constructor.

    Since: v1.0.0
    """
    for ep in entry_points(group=PANELS_GROUP):
        try:
            loaded = ep.load()
        except Exception as exc:
            logger.warning("Failed to load %s entry point %r", PANELS_GROUP, ep.name, exc_info=True)
            if problems is not None:
                problems(ep, f"failed to load: {exc}")
            continue
        for panel in loaded if isinstance(loaded, (list, tuple)) else [loaded]:
            if not isinstance(panel, Panel):
                if problems is not None:
                    problems(ep, f"published {type(panel).__name__}, expected Panel")
                logger.warning(
                    "%s entry point %r published %s -- skipping",
                    PANELS_GROUP,
                    ep.name,
                    type(panel).__name__,
                )
                continue
            dist = getattr(ep, "dist", None)
            if not registration_allowed(
                dist.name if dist else None, panel.id, logger, problems=problems, entry_point=ep
            ):
                continue
            existing = registry._panels.get(panel.id)
            if existing is panel:
                continue
            try:
                registry.register(panel)
            except DuplicatePanelError as exc:
                logger.warning("%s entry point %r: %s", PANELS_GROUP, ep.name, exc)
                if problems is not None:
                    problems(ep, str(exc))
    return registry


@dataclass(frozen=True)
class RunProbe:
    """What one run holds, as far as panel eligibility is concerned.

    A probe is cheap to keep: it names tables and metrics and the run's time
    window, never data. A run whose telemetry could not be queried gets a
    degraded probe (no metrics, ``error`` set) rather than failing the others.

    Since: v1.0.0
    """

    run_id: str
    """The run's id."""
    tables: frozenset[str]
    """Names of the tables the run holds data in."""
    metrics: frozenset[str]
    """Names of the OTel metrics the run recorded."""
    start_ms: int | None
    """First datapoint of any signal, in epoch milliseconds; None when unknown."""
    end_ms: int | None
    """Latest datapoint of any signal, in epoch milliseconds; None when unknown."""
    error: str | None = None
    """Why the run could not be queried; None when the probe is complete."""


def _int_or_none(value: object) -> int | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    return int(value)  # type: ignore[call-overload, no-any-return]


def table_needs(panels: Iterable[Panel]) -> frozenset[str]:
    """The lazy workspace parts ``panels``' ``requires`` name (none for core's)."""
    return needs_for_tables(t for p in panels for t in p.requires.tables)


def probe_runs(
    service: QueryService, run_ids: Sequence[str], *, needs: frozenset[str] = frozenset()
) -> dict[str, RunProbe]:
    """One probe per run. A run whose telemetry cannot be queried gets a degraded
    probe (no metrics, no window, ``error`` set) instead of failing the others.

    ``needs`` (``table_needs``) names the lazy parts whose tables eligibility
    asks about; their per-run caches are filled, the rest are not built."""
    ids = list(run_ids)
    try:
        return _probe_batch(service, ids, needs)
    except QueryError as batch_error:
        if len(ids) == 1:
            return {ids[0]: _degraded_probe(service, ids[0], str(batch_error), needs)}
    out: dict[str, RunProbe] = {}
    for run_id in ids:
        out.update(probe_runs(service, [run_id], needs=needs))
    return out


def _degraded_probe(
    service: QueryService, run_id: str, error: str, needs: frozenset[str]
) -> RunProbe:
    """No OTel metrics, but the run's own window from ``run.runs``, which needs
    no OTel data, so a finished run's non-OTel panels still get a window."""
    try:
        tables = service._tables_by_run([run_id], needs=needs).get(run_id, frozenset())
    except QueryError:
        tables = frozenset()
    window: dict = {}
    try:
        rows = service.query(
            WINDOW_FALLBACK_SQL, {"run_ids": [run_id]}, run_ids=[run_id]
        ).table.to_pylist()
        window = rows[0] if rows else {}
    except QueryError:
        pass
    return RunProbe(
        run_id=run_id,
        tables=frozenset(t for t in tables if not t.startswith("otel.")),
        metrics=frozenset(),
        start_ms=_int_or_none(window.get("start_ms")),
        end_ms=_int_or_none(window.get("end_ms")),
        error=error,
    )


def _probe_batch(
    service: QueryService, ids: list[str], needs: frozenset[str]
) -> dict[str, RunProbe]:
    tables = service._tables_by_run(ids, needs=needs)
    metric_rows = {
        r["run_id"]: r
        for r in service.query(PROBE_SQL, {"run_ids": ids}, run_ids=ids).table.to_pylist()
    }
    otel_window = {
        r["run_id"]: r
        for r in service.query(WINDOW_SQL, {"run_ids": ids}, run_ids=ids).table.to_pylist()
    }
    window_rows = {
        r["run_id"]: r
        for r in service.query(WINDOW_FALLBACK_SQL, {"run_ids": ids}, run_ids=ids).table.to_pylist()
    }
    out = {}
    for run_id in ids:
        metrics = metric_rows.get(run_id) or {}
        window = otel_window.get(run_id) or window_rows.get(run_id, {})
        out[run_id] = RunProbe(
            run_id=run_id,
            tables=tables.get(run_id, frozenset()),
            metrics=frozenset(metrics.get("metrics") or ()),
            start_ms=_int_or_none(window.get("start_ms")),
            end_ms=_int_or_none(window.get("end_ms")),
        )
    return out


class ProbeCache:
    """Probes, cached for finished runs by fingerprint; live runs re-probe.

    Given the ``panels`` registry, probes report the lazy tables its panels
    require (``table_needs``), read at each ``get`` so a late registration counts.

    Args:
        panels: Registry whose panels' required tables the probes cover.
            None probes only the always-present tables.

    Since: v1.0.0
    """

    def __init__(self, panels: PanelRegistry | None = None) -> None:
        self._lock = threading.Lock()
        self._panels = panels
        self._finished: dict[str, tuple[tuple, RunProbe]] = {}

    def get(self, service: QueryService, entries: Sequence[RunEntry]) -> dict[str, RunProbe]:
        """Probes for ``entries``, querying only runs not already cached.

        Args:
            service: Query service the runs are read through.
            entries: The runs to probe, as listed by ``QueryService.entries``.

        Returns:
            One probe per entry, keyed by run id.
        """
        needs = table_needs(self._panels.all()) if self._panels is not None else frozenset()
        out: dict[str, RunProbe] = {}
        todo: list[RunEntry] = []
        with self._lock:
            for entry in entries:
                hit = self._finished.get(entry.run_id)
                if hit is not None and hit[0] == (entry.fingerprint, needs):
                    out[entry.run_id] = hit[1]
                else:
                    todo.append(entry)
        if todo:
            fresh = probe_runs(service, [e.run_id for e in todo], needs=needs)
            with self._lock:
                for entry in todo:
                    out[entry.run_id] = fresh[entry.run_id]
                    if entry.state == "finished" and fresh[entry.run_id].error is None:
                        self._finished[entry.run_id] = (
                            (entry.fingerprint, needs),
                            fresh[entry.run_id],
                        )
        return out


def eligible(panel: Panel, probe: RunProbe) -> bool:
    """Whether the run behind ``probe`` holds what ``panel`` requires.

    Eligibility is decided from data (tables and metric names), not from a
    run's workload tag, because a live run has no manifest yet.

    Args:
        panel: The panel to test.
        probe: The run's probe.

    Returns:
        True when the run has every table and metric in ``panel.requires``.

    Since: v1.0.0
    """
    return (
        set(panel.requires.tables) <= probe.tables and set(panel.requires.metrics) <= probe.metrics
    )


def tabs_for(panels: Sequence[Panel], probes: Sequence[RunProbe]) -> list[str]:
    """Tabs with an eligible panel: core's first, then plugins' by publisher, logs/traces last.

    Only chart panels with a tab count.

    Args:
        panels: Chart panels to group, in registry order.
        probes: The runs a panel may be eligible for; a tab shows when any
            run makes one of its panels eligible.

    Returns:
        Tab names in display order.

    Since: v1.0.0
    """
    first_seen: dict[str, tuple[str, int]] = {}
    for index, panel in enumerate(panels):
        if panel.kind != "chart" or panel.tab is None:
            continue
        if not any(eligible(panel, p) for p in probes):
            continue
        first_seen.setdefault(panel.tab, (panel.id.split(".")[0], index))
    core = [t for t in CORE_TAB_ORDER if t in first_seen]
    trailing = [t for t in TRAILING_TABS if t in first_seen]
    rest = sorted(
        (t for t in first_seen if t not in core and t not in trailing), key=lambda t: first_seen[t]
    )
    return core + rest + trailing


def bucket_seconds(start_ms: int | None, end_ms: int | None, points: int = 300) -> int:
    """Bucket width in whole seconds that spreads a window over about ``points`` points.

    Panels bind the result as their ``bucket`` query parameter so a long run
    and a short one both come back as a readable number of points.

    Args:
        start_ms: Window start in epoch milliseconds, or None if unknown.
        end_ms: Window end in epoch milliseconds, or None if unknown.
        points: Target number of buckets across the window.

    Returns:
        At least 1; exactly 1 when either end is unknown or the window is empty.

    Since: v1.0.0
    """
    if start_ms is None or end_ms is None or end_ms <= start_ms:
        return 1
    return max(1, math.ceil((end_ms - start_ms) / 1000 / points))


@dataclass(frozen=True)
class PanelOutcome:
    """The result of running one panel. Failures are data, never raised.

    Exactly one of ``frame`` and ``error`` is set, so a caller can show a
    failed panel without losing the others. ``sql`` and ``params`` record
    what ran, for display or debugging.

    Since: v1.0.0
    """

    panel: Panel
    """The panel that ran."""
    frame: pd.DataFrame | None
    """The query result; None when the query failed."""
    error: str | None
    """The query error message; None on success."""
    sql: str
    """The panel's SQL as run."""
    params: dict = field(default_factory=dict)
    """The parameters the query was bound with."""
    missing: tuple[str, ...] = ()
    """Run ids the panel was asked for but that lack its data (compare)."""


def run_panel(
    panel: Panel,
    service: QueryService,
    probes: Sequence[RunProbe],
    params: Mapping[str, ParamValue] | None = None,
) -> PanelOutcome:
    """Run ``panel`` over the eligible runs. ``params`` are caller-supplied query
    parameters (a panel's own filters); they may not shadow the run set or window.

    Runs the panel is not eligible for are left out of the query and listed in
    the outcome's ``missing``. The query's time window spans the eligible runs.
    A panel parameter named ``severity`` that the caller does not supply
    defaults to the empty string.

    Args:
        panel: The panel to run.
        service: Query service the runs are read through.
        probes: Probes of the candidate runs; only eligible ones are queried.
        params: Extra query parameters. ``run_ids``, ``start_ms``, ``end_ms``
            and ``bucket`` are reserved.

    Returns:
        The outcome. A query error is in ``error``, not raised.

    Raises:
        ValueError: ``params`` uses a reserved name.

    Since: v1.0.0
    """
    clash = sorted(set(params or {}) & _RESERVED_PARAMS)
    if clash:
        raise ValueError(f"panel params {clash} clash with the reserved run and window params")
    runs = [p for p in probes if eligible(panel, p)]
    missing = tuple(p.run_id for p in probes if not eligible(panel, p))
    if not runs:
        return PanelOutcome(panel, pd.DataFrame(), None, panel.sql, {}, missing)
    # A run with no end yet (live, no datapoint) is open: its window runs to now.
    now_ms = int(time.time() * 1000)
    windows = [
        (p.start_ms, p.end_ms if p.end_ms is not None else max(now_ms, p.start_ms))
        for p in runs
        if p.start_ms is not None
    ]
    start = min((w[0] for w in windows), default=now_ms)
    end = max((w[1] for w in windows), default=now_ms)
    # The window only filters; the bucket comes from the longest single run, so
    # runs days apart (compare) keep ~300 points each instead of sharing them.
    spans = [e - b for b, e in windows]
    run_ids = [p.run_id for p in runs]
    bound: dict[str, ParamValue] = {
        "run_ids": run_ids,
        "start_ms": start,
        "end_ms": end,
        "bucket": bucket_seconds(0, max(spans)) if spans else 1,
    }
    bound.update(params or {})
    if "{severity:String}" in panel.sql:
        bound.setdefault("severity", "")
    try:
        result = service.query(panel.sql, bound, run_ids=run_ids)
    except QueryError as exc:
        return PanelOutcome(panel, None, str(exc), panel.sql, bound, missing)
    return PanelOutcome(panel, result.table.to_pandas(), None, panel.sql, bound, missing)


def compare_frame(
    panel: Panel, frame: pd.DataFrame, probes: Sequence[RunProbe]
) -> tuple[pd.DataFrame, ChartSpec]:
    """One averaged line per run, x rebased to seconds since that run's start.

    Every per-rank, per-GPU or per-interface series of a run is averaged into
    one line: 32 ranks times N runs is unreadable as an overlay. The x-axis
    stays elapsed time rather than sample index, so a gap in a run's data
    stays visible.

    Args:
        panel: The chart panel the frame came from.
        frame: The panel's result over several runs.
        probes: The runs, in the order their lines should appear.

    Returns:
        The reshaped frame and the panel's chart spec adjusted to draw it.

    Raises:
        ValueError: ``panel`` has no chart (a ``runs_column`` panel).

    Since: v1.0.0
    """
    if panel.chart is None:
        raise ValueError(f"panel {panel.id!r} has no chart to compare")
    spec = panel.chart
    fields = type(spec).model_fields
    df = frame.copy()
    y = getattr(spec, "y", None)
    if panel.time_column and panel.time_column in df and y in df:
        df = df.groupby(["run_id", panel.time_column], as_index=False)[y].mean()
    update: dict[str, str] = {}
    if "color_by" in fields:
        update["color_by"] = "run_id"
    if panel.time_column and panel.time_column in df and "x" in fields:
        starts = {p.run_id: p.start_ms for p in probes}
        t = pd.to_datetime(df[panel.time_column], utc=True)
        origin = pd.to_datetime(df["run_id"].map(starts), unit="ms", utc=True)
        df["elapsed_s"] = (t - origin).dt.total_seconds()
        update["x"] = "elapsed_s"
    if "run_id" in df:
        # The renderer groups by sorted color_by value; an ordered categorical
        # makes the traces (legend, colours) follow the order the runs were given.
        order = [p.run_id for p in probes]
        df["run_id"] = pd.Categorical(df["run_id"], categories=order, ordered=True)
    return df, spec.model_copy(update=update)


def check_panel(panel: Panel, runs_dir: Path) -> list[str]:
    """Problems running ``panel`` against the runs under ``runs_dir``.

    A conformance helper: run it in a test against a fixture tree that meets
    the panel's ``requires``. An empty list means the panel is fine.

    It runs the panel the way a viewer does, over every fixture run the
    panel is eligible for, and reports the first problem found: no eligible
    run, a query error, an empty result, a ``runs_column`` result without
    ``run_id`` and ``value``, a table's columns missing from the result, or
    a chart that fails to render.

    Args:
        panel: Panel to check.
        runs_dir: Runs directory holding fixture run directories, laid
            out as a viewer reads them (one directory per run).

    Returns:
        Problem messages, each prefixed with the panel id; empty when the
        panel ran and rendered.

    Example:
        ```python {.illustrative}
        from pathlib import Path

        from fabricgym.reporting import check_panel

        from my_plugin.panels import PANELS


        def test_panels_render() -> None:
            fixtures = Path(__file__).parent / "fixtures" / "results"
            for panel in PANELS:
                assert check_panel(panel, fixtures) == []
        ```

    Since: v1.0.0
    """
    from fabricgym._reporting.roles import RoleRegistry
    from fabricgym._reporting.sources import SourceRegistry
    from fabricgym._reporting.workspace.workspace import SqlWorkspace

    service = QueryService(
        SqlWorkspace(runs_dir, source_registry=SourceRegistry(), role_registry=RoleRegistry())
    )
    try:
        ids = [e.run_id for e in service.entries()]
        probes = list(probe_runs(service, ids, needs=table_needs([panel])).values())
        if not any(eligible(panel, p) for p in probes):
            return [f"{panel.id}: no fixture run meets requires {panel.requires}"]
        outcome = run_panel(panel, service, probes)
        if outcome.error:
            return [f"{panel.id}: {outcome.error}"]
        assert outcome.frame is not None
        if outcome.frame.empty:
            return [f"{panel.id}: the query returned no rows for its fixture"]
        if panel.kind == "runs_column":
            lacking = {"run_id", "value"} - set(outcome.frame.columns)
            return [f"{panel.id}: runs_column result lacks {sorted(lacking)}"] if lacking else []
        assert panel.chart is not None
        if isinstance(panel.chart, TableSpec):
            lacking = {c.col for c in panel.chart.columns} - set(outcome.frame.columns)
            return [f"{panel.id}: table columns missing: {sorted(lacking)}"] if lacking else []
        try:
            render_chart(panel.chart, outcome.frame)
        except (ChartRenderError, KeyError, ValueError) as exc:
            return [f"{panel.id}: {exc}"]
        return []
    finally:
        service.close()
