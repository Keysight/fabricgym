"""Run-directory builders for tests: a committed run and its OTel tables.

A plugin's panels, readers and reports read run directories, and a test
needs one without a fabric. These helpers write one in the same layout a
real run commits, so the results tree, a viewer and the report
readers accept it.

Start with [`finished_run`][fabricgym.testing.finished_run], which writes
the manifest and, optionally, the time series and CSV artifacts. Then add
OpenTelemetry tables in the pinned schema with
[`write_gauge`][fabricgym.testing.write_gauge],
[`write_logs`][fabricgym.testing.write_logs] and
[`write_spans`][fabricgym.testing.write_spans], or decode a captured
collector spool with [`write_spool`][fabricgym.testing.write_spool].
[`write_experiment_record`][fabricgym.testing.write_experiment_record] writes
an experiment record, with an optional plan event, under a results root.
[`T0_NS`][fabricgym.testing.T0_NS] is a fixed timestamp to build rows
from, so a fixture's output does not change from one run to the next.
[`role_violations`][fabricgym.testing.role_violations] checks a frame
against a role's contract, as a report run judges it.
[`plugin_problems`][fabricgym.testing.plugin_problems] lists every way core
would refuse or drop an installed plugin distribution's entry points.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import pyarrow as pa

from fabricgym._domain.schemas_v3 import MANIFEST_SCHEMA_VERSION
from fabricgym._infrastructure.telemetry.otel import writer
from fabricgym._infrastructure.telemetry.otel.mapping import map_request
from fabricgym._infrastructure.telemetry.otel.reader import otel_dir
from fabricgym._infrastructure.telemetry.otel.schema import SIGNALS

if TYPE_CHECKING:
    from fabricgym._domain.results import WorkloadMetrics
    from fabricgym._domain.workloads.registry import WorkloadDefinition
    from fabricgym._infrastructure.workloads.process_log import WorkloadResult
    from fabricgym._reporting.roles import RoleSpec
    from fabricgym._reporting.schema import TableSchema

__all__ = [
    "T0_NS",
    "finished_run",
    "plugin_problems",
    "role_violations",
    "write_experiment_record",
    "write_gauge",
    "write_logs",
    "write_spans",
    "write_spool",
]

T0_NS = 1_791_249_944_000_000_000
"""A fixed timestamp in nanoseconds since the epoch, for building fixture rows.

Since: v1.0.0
"""


def _roller(run_dir: Path, table: str) -> writer.TableRoller:
    """A roller that numbers after the parts already present, so each call adds a part
    (a fresh roller starts at part-00000 and would replace the first call's rows).

    Raises ``ValueError`` once the table is compacted: the reader prefers the compacted
    file and ignores live parts, so a later write would be silently hidden."""
    if (otel_dir(run_dir) / f"{table}.parquet").exists():
        raise ValueError(
            f"{table} was already compacted (compact=True compacts every OTel table in the "
            "run), so rows written now would be hidden from readers; pass compact=True only "
            "on the run's final write"
        )
    roller = writer.TableRoller(otel_dir(run_dir) / "parts", table)
    roller._next = len(list(roller.directory.glob("part-*.parquet")))
    return roller


def _attrs(values: dict[str, str]) -> list[dict[str, Any]]:
    return [{"key": k, "value": {"stringValue": v}} for k, v in values.items()]


def write_gauge(
    run_dir: Path,
    metrics: dict[str, list[tuple[int, float, dict[str, str]]]],
    *,
    resource: dict[str, str] | None = None,
    compact: bool = False,
) -> None:
    """Gauge datapoints ``{name: [(t_ns, value, attributes)]}`` as a new live part.

    Builds an OTLP metrics request and decodes it through the same mapping a
    run's collector uses, so the rows land in ``otel_metrics_gauge`` with the
    columns a panel or reader queries. Calls accumulate as parts: write
    several hosts or metrics with several calls.

    Args:
        run_dir: The run directory, e.g. from
            [`finished_run`][fabricgym.testing.finished_run].
        metrics: Datapoints by metric name. Each is ``(t_ns, value,
            attributes)``: a timestamp in nanoseconds since the epoch
            (start from [`T0_NS`][fabricgym.testing.T0_NS]), a float, and the
            datapoint's attributes as string pairs (``{}`` for none).
        resource: Resource attributes for every datapoint in this call.
            None means ``{"host.name": "h1"}``.
        compact: Compact the run's OTel tables after this write, as a
            finished run's are. It compacts every OTel table in the run, not
            just this one, so pass True only on the run's final write of any
            kind; a later write to a compacted table raises ``ValueError``.

    Raises:
        ValueError: If the run's tables were already compacted.

    Example:
        ```python
        from fabricgym import telemetry, testing

        def test_reads_gpu_util(tmp_path):
            run = testing.finished_run(tmp_path, "r1")
            testing.write_gauge(
                run,
                {"gpu.util": [(testing.T0_NS + i * 10**9, 50.0 + i, {"gpu": "0"}) for i in range(3)]},
                resource={"host.name": "h2"},
            )
            table = telemetry.read_otel_table(run, "otel_metrics_gauge")
            assert sorted(table["Value"].to_pylist()) == [50.0, 51.0, 52.0]
        ```

    Since: v1.0.0
    """
    req = {
        "resourceMetrics": [
            {
                "resource": {"attributes": _attrs(resource or {"host.name": "h1"})},
                "scopeMetrics": [
                    {
                        "scope": {},
                        "metrics": [
                            {
                                "name": name,
                                "gauge": {
                                    "dataPoints": [
                                        {
                                            "timeUnixNano": str(t),
                                            "asDouble": v,
                                            "attributes": _attrs(a),
                                        }
                                        for t, v, a in points
                                    ]
                                },
                            }
                            for name, points in metrics.items()
                        ],
                    }
                ],
            }
        ]
    }
    roller = _roller(run_dir, "otel_metrics_gauge")
    roller.append(map_request("metrics", req)["otel_metrics_gauge"])
    roller.roll()
    if compact:
        writer.compact_all(otel_dir(run_dir))


def write_logs(
    run_dir: Path, records: list[tuple[int, str, str]], *, compact: bool = False
) -> None:
    """Log records ``[(t_ns, severity, body)]`` as a new live part of ``otel_logs``.

    ``host.name`` is fixed at ``h1`` (no ``resource`` parameter). Calls
    accumulate as parts.

    Args:
        run_dir: The run directory, e.g. from
            [`finished_run`][fabricgym.testing.finished_run].
        records: One ``(t_ns, severity, body)`` per record: a timestamp in
            nanoseconds since the epoch, a severity text such as ``"INFO"``
            or ``"ERROR"``, and the message body.
        compact: Compact the run's OTel tables after this write, as a
            finished run's are. It compacts every OTel table in the run, not
            just this one, so pass True only on the run's final write of any
            kind; a later write to a compacted table raises ``ValueError``.

    Raises:
        ValueError: If the run's tables were already compacted.

    Since: v1.0.0
    """
    req = {
        "resourceLogs": [
            {
                "resource": {"attributes": _attrs({"host.name": "h1"})},
                "scopeLogs": [
                    {
                        "scope": {},
                        "logRecords": [
                            {
                                "timeUnixNano": str(t),
                                "severityText": sev,
                                "body": {"stringValue": body},
                            }
                            for t, sev, body in records
                        ],
                    }
                ],
            }
        ]
    }
    roller = _roller(run_dir, "otel_logs")
    roller.append(map_request("logs", req)["otel_logs"])
    roller.roll()
    if compact:
        writer.compact_all(otel_dir(run_dir))


def write_spans(
    run_dir: Path,
    spans: list[tuple[int, int, str, str]],
    *,
    service: str = "svc",
    compact: bool = False,
) -> None:
    """Spans ``[(start_ns, end_ns, name, status)]`` as a new live part of ``otel_traces``.

    Trace and span ids derive from the record index, so repeated calls
    repeat ids. ``host.name`` is fixed at ``h1``. Calls accumulate as parts.

    Args:
        run_dir: The run directory, e.g. from
            [`finished_run`][fabricgym.testing.finished_run].
        spans: One ``(start_ns, end_ns, name, status)`` per span: start and
            end in nanoseconds since the epoch, the span name, and its
            status, one of ``"OK"``, ``"ERROR"`` or ``"UNSET"`` (anything
            else raises ``KeyError``).
        service: The ``service.name`` resource attribute for every span in
            this call.
        compact: Compact the run's OTel tables after this write, as a
            finished run's are. It compacts every OTel table in the run, not
            just this one, so pass True only on the run's final write of any
            kind; a later write to a compacted table raises ``ValueError``.

    Raises:
        ValueError: If the run's tables were already compacted.

    Since: v1.0.0
    """
    codes = {"UNSET": 0, "OK": 1, "ERROR": 2}
    req = {
        "resourceSpans": [
            {
                "resource": {"attributes": _attrs({"service.name": service, "host.name": "h1"})},
                "scopeSpans": [
                    {
                        "scope": {},
                        "spans": [
                            {
                                "traceId": f"{i + 1:032x}",
                                "spanId": f"{i + 1:016x}",
                                "name": name,
                                "kind": 1,
                                "startTimeUnixNano": str(start),
                                "endTimeUnixNano": str(end),
                                "status": {"code": codes[status]},
                            }
                            for i, (start, end, name, status) in enumerate(spans)
                        ],
                    }
                ],
            }
        ]
    }
    roller = _roller(run_dir, "otel_traces")
    roller.append(map_request("traces", req)["otel_traces"])
    roller.roll()
    if compact:
        writer.compact_all(otel_dir(run_dir))


def write_spool(run_dir: Path, spool_dir: Path) -> dict[str, int]:
    """Decode a collector spool into the run's OTel tables, through the same mapping a
    run's collection uses, then compact them, as a finished run's are.

    ``spool_dir`` holds ``<signal>.jsonl`` or ``<signal>.jsonl.zst`` for any of
    ``metrics``, ``logs`` and ``traces``, one OTLP JSON export request per line: a
    run's ``telemetry/otel/spool``, or a copy kept as a fixture. Returns the rows
    decoded per signal present. It compacts every OTel table in the run, so call it
    after any other write; a later write to a compacted table raises ``ValueError``.

    Args:
        run_dir: The run directory the tables are written into, e.g. from
            [`finished_run`][fabricgym.testing.finished_run].
        spool_dir: Directory holding the spool files. Signals with no file
            are skipped; a plain ``.jsonl`` wins over a ``.jsonl.zst`` for
            the same signal.

    Returns:
        Rows decoded per signal, keyed ``"metrics"``, ``"logs"`` or
        ``"traces"``; only signals with a spool file appear.

    Raises:
        FileNotFoundError: If ``spool_dir`` holds no spool file for any
            signal.
        ValueError: If the run's tables were already compacted.

    Since: v1.0.0
    """
    decoded: dict[str, int] = {}
    for signal in SIGNALS:
        plain, zst = spool_dir / f"{signal}.jsonl", spool_dir / f"{signal}.jsonl.zst"
        if plain.exists():
            data = plain.read_bytes()
        elif zst.exists():
            with pa.input_stream(str(zst), compression="zstd") as f:
                data = f.read()
        else:
            continue
        rollers: dict[str, writer.TableRoller] = {}
        decoded[signal] = 0
        for line in data.splitlines():
            if not line.strip():
                continue
            for table, rows in map_request(signal, json.loads(line)).items():
                if table not in rollers:
                    rollers[table] = _roller(run_dir, table)
                rollers[table].append(rows)
                decoded[signal] += len(rows)
        for roller in rollers.values():
            roller.roll()
    if not decoded:
        raise FileNotFoundError(f"no metrics, logs or traces spool file in {spool_dir}")
    writer.compact_all(otel_dir(run_dir))
    return decoded


def finished_run(
    base: Path,
    run_id: str,
    *,
    tags: dict[str, Any] | None = None,
    start: str = "2026-10-01T10:00:00+00:00",
    end: str = "2026-10-01T10:05:00+00:00",
    timeseries: pd.DataFrame | None = None,
    artifacts: dict[str, pd.DataFrame] | None = None,
    result: WorkloadResult | WorkloadMetrics | None = None,
    workload: WorkloadDefinition | None = None,
) -> Path:
    """A committed run: manifest, optional timeseries.parquet and ``artifacts/<tag>_<kind>.csv``.

    The starting point for a fixture: the directory looks like one a real
    run committed, so the results tree, a viewer and report readers
    accept it. The manifest is minimal (no metrics) unless you pass ``result``,
    which writes the manifest a real run commits for that workload output. Add OTel tables with
    [`write_gauge`][fabricgym.testing.write_gauge],
    [`write_logs`][fabricgym.testing.write_logs],
    [`write_spans`][fabricgym.testing.write_spans] or
    [`write_spool`][fabricgym.testing.write_spool].

    Args:
        base: The results root to create the run under; the run lands in
            ``base/run_id``. Several runs under one ``base`` form a results
            tree a reader can scan.
        run_id: The run's id and directory name, e.g.
            ``"2026-10-01T10-00-00"``. The directory must not exist yet.
        tags: The manifest's tags. None means ``{"workload": "demo",
            "fabric": "lab", "descriptive_name": "<run_id>-name"}``; a
            mapping replaces that whole default rather than merging into it.
        start: Run start as an ISO 8601 timestamp; also the manifest's
            ``timestamp``.
        end: Run end as an ISO 8601 timestamp.
        timeseries: Written as ``timeseries.parquet`` when given: long-form
            rows with ``metric``, ``timestamp`` (epoch milliseconds),
            ``value`` and the label columns ``node``, ``interface``,
            ``qdisc``, ``priority``, ``queue`` (missing ones read as empty).
            None writes no file.
        artifacts: CSV artifacts by filename stem, each written as
            ``artifacts/<stem>.csv`` without an index column. Name them
            ``<tag>_<kind>`` (e.g. ``"t1_qp"``) to be found by readers that
            glob a run's artifacts.
        result: A runner's output, a
            [`WorkloadResult`][fabricgym.workloads.WorkloadResult] or bare
            [`WorkloadMetrics`][fabricgym.workloads.WorkloadMetrics]. When given,
            the manifest is the one a real run writes, through the same code: it
            carries the metrics, the ``plugins`` block from
            ``manifest_artifacts``, the declared ``plugin_artifacts`` and
            ``plugin_owners``. Fixture values are fixed (``id`` 1, git sha
            ``abc123``, topology ``lab``/``containerlab``, empty environment). The
            workload kind is ``tags["workload"]``, default ``"demo"``. None writes
            the minimal manifest above.
        workload: The
            [`WorkloadDefinition`][fabricgym.workloads.WorkloadDefinition] that
            declares the result's artifacts. Without it every entry in
            ``result.metrics.artifacts`` is dropped as undeclared, as a run does
            for a workload that is not registered. Ignored when ``result`` is None.

    Returns:
        The new run directory.

    Raises:
        FileExistsError: If ``base/run_id`` already exists.

    Example:
        ```python
        import pandas as pd

        from fabricgym import testing

        def test_two_runs(tmp_path):
            a = testing.finished_run(tmp_path, "a", tags={"workload": "demo"})
            b = testing.finished_run(
                tmp_path, "b", artifacts={"t1_qp": pd.DataFrame({"qp": [7]})}
            )
            testing.write_logs(b, [(testing.T0_NS, "INFO", "done")], compact=True)
            assert (b / "artifacts" / "t1_qp.csv").exists()

        def test_plugin_block(tmp_path):
            from fabricgym.workloads import WorkloadMetrics, WorkloadResult

            result = WorkloadResult(
                metrics=WorkloadMetrics(jct_seconds=1.0),
                manifest_artifacts={"plugins": {"acme.gen": {"k": 1}}},
            )
            run = testing.finished_run(tmp_path, "c", result=result)
            assert "acme.gen" in (run / "manifest.json").read_text()
        ```

    Since: v1.0.0
    """
    run_dir = base / run_id
    run_dir.mkdir(parents=True)
    if result is not None:
        _write_result_manifest(run_dir, run_id, tags, start, end, result, workload)
        return _finish_run_dir(run_dir, timeseries, artifacts)
    manifest = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "run_id": run_id,
        "timestamp": start,
        "git_sha": "abc123",
        "tags": tags or {"workload": "demo", "fabric": "lab", "descriptive_name": f"{run_id}-name"},
        "timing": {"start_time": start, "end_time": end},
        "metrics": {},
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest))
    return _finish_run_dir(run_dir, timeseries, artifacts)


def _finish_run_dir(
    run_dir: Path, timeseries: pd.DataFrame | None, artifacts: dict[str, pd.DataFrame] | None
) -> Path:
    if timeseries is not None:
        timeseries.to_parquet(run_dir / "timeseries.parquet", index=False)
    for name, frame in (artifacts or {}).items():
        (run_dir / "artifacts").mkdir(exist_ok=True)
        frame.to_csv(run_dir / "artifacts" / f"{name}.csv", index=False)
    return run_dir


def _write_result_manifest(
    run_dir: Path,
    run_id: str,
    tags: dict[str, Any] | None,
    start: str,
    end: str,
    result: WorkloadResult | WorkloadMetrics,
    workload: WorkloadDefinition | None,
) -> None:
    """Write the manifest a real run commits for ``result``, via the orchestrator's code."""
    from datetime import datetime

    from fabricgym._application.run_manifest import apply_workload_output
    from fabricgym._domain.results import RunResults, WorkloadMetrics

    metrics = result if isinstance(result, WorkloadMetrics) else result.metrics
    manifest_artifacts = getattr(result, "manifest_artifacts", None) or {}
    run_tags = (
        tags
        if tags is not None
        else {"workload": "demo", "fabric": "lab", "descriptive_name": f"{run_id}-name"}
    )
    results = RunResults(
        id=1,
        run_id=run_id,
        run_name=run_id,
        metrics=metrics,
        start_time=datetime.fromisoformat(start),
        end_time=datetime.fromisoformat(end),
        git_sha="abc123",
        topology_info={"name": "lab", "type": "containerlab"},
        tags=run_tags,
    )
    apply_workload_output(
        results,
        metrics=metrics,
        manifest_artifacts=manifest_artifacts,
        workload=workload,
        workload_kind=str(run_tags.get("workload", "demo")),
    )
    results.save_to_directory(run_dir)


def write_experiment_record(
    results_root: Path,
    name: str,
    methodology: str,
    *,
    target: str = "t",
    plan: tuple[Sequence[str], bool, str] | None = None,
    params: Mapping[str, Any] | None = None,
    preset: str | None = None,
    impairments: Sequence[Mapping[str, Any]] = (),
) -> Path:
    """An experiment record under a results root, as ``fabricgym experiment create`` writes it.

    The record is written to ``<results_root>/experiments/<name>/experiment.yaml``
    with the given parameters (none by default), unvalidated; the methodology
    need not be installed. With
    ``plan``, the experiment's event log also gets a ``plan`` event. A record
    with no runs groups as ``created`` in
    [`group_experiments`][fabricgym.methodologies.group_experiments].

    Args:
        results_root: The results root to write under.
        name: The experiment's name, which is also its directory name.
        methodology: The methodology id the record names.
        target: The record's target.
        plan: ``(slots, complete, key)`` for a plan event: the planned slot
            ids, whether the plan is complete, and the comparability key it
            was made under. None writes no event log.
        params: The record's parameters, as written.
        preset: The preset name the record says it came from.
        impairments: The record's impairments, each as its YAML mapping.

    Returns:
        The experiment directory.

    Raises:
        RecordError: If the name is invalid or a record of that name exists;
            see [`RecordError`][fabricgym.methodologies.RecordError].

    Example:
        ```python
        from fabricgym import methodologies, testing

        def test_fresh_record(tmp_path):
            testing.write_experiment_record(tmp_path, "fresh", "demo.sweep")
            (found,) = methodologies.group_experiments(
                methodologies.MethodologyRegistry(), [], tmp_path
            )
            assert found.status == "created"
        ```

    Since: v1.0.0
    """
    from fabricgym._methodologies.events import JOURNAL, EventLog
    from fabricgym._methodologies.record import write_bare_record

    directory = write_bare_record(
        results_root,
        name,
        methodology,
        target=target,
        params=params,
        preset=preset,
        impairments=impairments,
    )
    if plan is not None:
        slots, complete, key = plan
        EventLog(directory / JOURNAL).append("plan", slots=list(slots), complete=complete, key=key)
    return directory


def role_violations(frame: pd.DataFrame, role: RoleSpec | TableSchema) -> list[str]:
    """Every way `frame` breaks a role's schema, as a report run judges it.

    A provider's test passes its adapted frame and expects `[]`. The checks
    are the ones a report applies before binding the frame: every column is
    present, each has its declared dtype (an integer column passes as
    `float`), and no two rows share the row grain.

    Args:
        frame: The frame to check, typically a provider's adapted output.
        role: A [`RoleSpec`][fabricgym.reporting.RoleSpec], or a
            [`TableSchema`][fabricgym.reporting.TableSchema] directly.

    Returns:
        One message per violation, in check order (missing columns, then
        dtypes, then grain); empty when the frame conforms.

    Example:
        ```python
        import pandas as pd

        from fabricgym import reporting, testing

        schema = reporting.TableSchema(
            columns=[reporting.Column("pair", str), reporting.Column("p99_us", float)],
            row_grain=("pair",),
        )
        assert testing.role_violations(pd.DataFrame({"pair": ["a"], "p99_us": [3]}), schema) == []
        assert testing.role_violations(pd.DataFrame({"pair": ["a"]}), schema) == [
            "column 'p99_us' is missing from the frame"
        ]
        ```

    Since: v1.0.0
    """
    from fabricgym._reporting.roles import RoleSpec
    from fabricgym._reporting.schema import validate_frame

    schema = role.schema if isinstance(role, RoleSpec) else role
    return [v.detail for v in validate_frame(frame, schema)]


def plugin_problems(distribution: str) -> list[str]:
    """Every way core would refuse or drop an installed distribution's plugins.

    A plugin package's test asserts this is `[]`. Each of the distribution's
    entry points in a `fabricgym.*` group is checked the way core reads it:
    a registry group (workloads, impairments, fabric templates, NOS, setup,
    methodologies, reports, roles, sources, panels) runs that registry's own
    discovery into a fresh registry, so the check is the same code a run uses
    and the default registries are not touched. Discovery's other effects
    still happen: a namespace refusal is logged once and recorded where
    `fabricgym plugins list` reads refusals, and a `fabricgym.setup` entry
    point that fails to load still emits an installation notice. That catches an entry
    point that fails to load, publishes the wrong type, registers a name
    outside the package's declared namespace, or collides with a name already
    registered. A `fabricgym.namespace`, `fabricgym.site_files` or
    `fabricgym.docs` entry point only has to load, and the namespace
    declaration must be accepted. A `fabricgym.*` group core does not read is
    reported too, since its entry points would be silently ignored.

    Discovery reads every installed distribution, as it does at run time, so
    a collision with another installed package is found; only problems with
    this distribution's own entry points are returned.

    Args:
        distribution: The distribution name, as `pip` knows it
            (`"fabricgym-acme"`).

    Returns:
        One message per problem, each `"<group>:<entry point>: <reason>"`,
        sorted; empty when core accepts everything the distribution publishes.

    Raises:
        importlib.metadata.PackageNotFoundError: `distribution` is not
            installed. A misspelt name fails rather than passing with `[]`.

    Example:
        ```python
        from fabricgym import testing


        def test_core_accepts_every_entry_point():
            assert testing.plugin_problems("fabricgym-acme") == []
        ```

    Since: v1.0.0
    """
    from fabricgym._methodologies.plugin_check import plugin_problems as check

    return check(distribution)
