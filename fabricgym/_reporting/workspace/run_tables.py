# fabricgym/_reporting/workspace/run_tables.py
"""The ``run.*`` schema: data as stored, readable without any plugin
(docs/site/contributing/design/runs-workspace.md#run-schema)."""

from __future__ import annotations

import csv
import re
from collections.abc import Sequence
from datetime import datetime, timezone

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv

from fabricgym._infrastructure.telemetry.otel.sql import quote_literal
from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.workspace.catalog import RunEntry

TIMESERIES_STRUCTURE = (
    "metric String, timestamp Int64, value Nullable(Float64), node String, interface String, "
    "qdisc String, priority String, queue String"
)
"""Every column the exporters write to timeseries.parquet. A file missing some
reads them as empty (``input_format_parquet_allow_missing_columns``). A new
exporter column is invisible until it is added here.

Only ``value`` can be null: the exporter writes a NaN sample from a float64
frame, which Arrow stores as a null, and a non-Nullable column would read it
as 0. The label columns are always written as strings (``""`` when a label is
absent) and ``timestamp`` as int64, so they stay non-Nullable, which also
keeps a missing label column reading as ``""`` rather than NULL."""

_TS = pa.timestamp("ms", tz="UTC")
RUNS_SCHEMA = pa.schema(
    [
        ("run_id", pa.string()),
        ("state", pa.string()),
        ("started", _TS),
        ("ended", _TS),
        ("duration_s", pa.float64()),
        ("workload", pa.string()),
        ("fabric", pa.string()),
        ("descriptive_name", pa.string()),
        ("tags", pa.map_(pa.string(), pa.string())),
        ("git_sha", pa.string()),
        ("schema_version", pa.string()),
        ("reason", pa.string()),
    ]
)


def sql_name(qualified: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", qualified)


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _from_run_id(run_id: str) -> datetime | None:
    # Run ids carry the producing host's local time, unzoned (a known limitation); read as UTC.
    try:
        return datetime.strptime(run_id[:19], "%Y-%m-%dT%H-%M-%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def run_name(manifest: dict) -> str | None:
    """The name a run is listed under: the CLI's ``descriptive_name`` tag, else the
    manifest's top-level ``run_name``, which every run records.

    This is the name the `run.runs` table and the results listing show, so a
    caller labelling a run should use it rather than the run id.

    Args:
        manifest: A parsed run manifest.

    Returns:
        The name, or `None` when the manifest records none.

    Since: v1.0.0
    """
    tags = manifest.get("tags")
    named = tags.get("descriptive_name") if isinstance(tags, dict) else None
    return named or manifest.get("run_name") or None


def _row(entry: RunEntry) -> dict:
    manifest = entry.manifest or {}
    tags = manifest.get("tags") or {}
    topology = manifest.get("topology")
    topology = topology if isinstance(topology, dict) else {}
    timing = manifest.get("timing") or {}
    started = _parse_time(timing.get("start_time")) or _parse_time(manifest.get("timestamp"))
    started = started or _from_run_id(entry.run_id)
    ended = _parse_time(timing.get("end_time"))
    version = manifest.get("schema_version")
    return {
        "run_id": entry.run_id,
        "state": entry.state,
        "started": started,
        "ended": ended,
        "duration_s": (ended - started).total_seconds() if started and ended else None,
        "workload": tags.get("workload"),
        # The topology name, as reports' ``fabric`` column has it; the tag is the
        # orchestrator's regex guess from that name and is absent for most names.
        "fabric": topology.get("name") or tags.get("fabric"),
        "descriptive_name": run_name(manifest),
        "tags": [(str(k), str(v)) for k, v in tags.items()],
        "git_sha": manifest.get("git_sha"),
        "schema_version": None if version is None else str(version),
        "reason": entry.reason,
    }


def runs_table(entries: Sequence[RunEntry]) -> pa.Table:
    """One row per run, live and incomplete runs included."""
    return pa.Table.from_pylist([_row(e) for e in entries], schema=RUNS_SCHEMA)


def timeseries_ddl(entries: Sequence[RunEntry]) -> list[str]:
    """Statements that recreate ``run.timeseries`` over every queryable run's file."""
    selects = [
        f"SELECT '{quote_literal(e.run_id)}' AS run_id, * FROM file("
        f"'{quote_literal(str((e.path / 'timeseries.parquet').resolve()))}', Parquet, "
        f"'{TIMESERIES_STRUCTURE}')"
        for e in entries
        if e.queryable and (e.path / "timeseries.parquet").exists()
    ]
    statements = ["DROP TABLE IF EXISTS run.timeseries"]
    if selects:
        statements.append(f"CREATE VIEW run.timeseries AS {' UNION ALL '.join(selects)}")
    else:
        statements.append(
            f"CREATE TABLE run.timeseries (run_id String, {TIMESERIES_STRUCTURE}) ENGINE = Memory"
        )
    return statements


def _trials(entry: RunEntry) -> list[dict]:
    # The scan already parsed the manifest; don't read it from disk again.
    loader = (
        RunDataLoader.from_manifest(entry.manifest, entry.path)
        if entry.manifest is not None
        else RunDataLoader(entry.path)
    )
    plugins = (entry.manifest or {}).get("artifacts", {}).get("plugins")
    if plugins:
        return [t for namespace in plugins for t in loader.plugin_artifact_paths(namespace)]
    return loader.plugin_artifact_paths("")  # no declared block: glob artifacts/<tag>_<kind>.csv


def artifact_frames(entry: RunEntry) -> dict[str, pa.Table]:
    """Every trial's CSV artifacts, unioned per kind, with ``run_id`` and ``trial``."""
    per_kind: dict[str, list[pa.Table]] = {}
    for trial in _trials(entry):
        for kind, relative in (trial.get("files") or {}).items():
            path = entry.path / relative
            if path.suffix != ".csv" or not path.exists():
                continue
            table = pacsv.read_csv(path)
            table = table.add_column(
                0, "trial", pa.array([trial["tag"]] * table.num_rows, pa.string())
            )
            table = table.add_column(
                0, "run_id", pa.array([entry.run_id] * table.num_rows, pa.string())
            )
            per_kind.setdefault(sql_name(kind), []).append(table)
    return {kind: unify_tables(tables)[0] for kind, tables in per_kind.items()}


def artifact_headers(entry: RunEntry) -> dict[str, list[str]]:
    """The columns ``artifact_frames`` would yield per kind, from each CSV's
    header line alone: ``run_id``, ``trial``, then every header name in the
    order the union first meets it. A file whose header cannot be read is
    skipped; the build reports why."""
    per_kind: dict[str, dict[str, None]] = {}
    for trial in _trials(entry):
        for kind, relative in (trial.get("files") or {}).items():
            path = entry.path / relative
            if path.suffix != ".csv" or not path.exists():
                continue
            try:
                with path.open(newline="", encoding="utf-8-sig") as handle:
                    header = next(csv.reader(handle))
            except (OSError, UnicodeDecodeError, StopIteration, csv.Error):
                continue
            columns = per_kind.setdefault(sql_name(kind), dict.fromkeys(("run_id", "trial")))
            columns.update(dict.fromkeys(header))
    return {kind: list(columns) for kind, columns in per_kind.items()}


def unify_tables(tables: Sequence[pa.Table]) -> tuple[pa.Table, list[str]]:
    """``tables`` concatenated: missing columns null, conflicting ones read as String."""
    types: dict[str, set[pa.DataType]] = {}
    for table in tables:
        for field in table.schema:
            if not pa.types.is_null(field.type):
                types.setdefault(field.name, set()).add(field.type)
    conflicts = sorted(name for name, seen in types.items() if len(seen) > 1)
    cast = []
    for table in tables:
        for name in conflicts:
            if name in table.schema.names:
                index = table.schema.get_field_index(name)
                table = table.set_column(index, name, pc.cast(table.column(name), pa.string()))
        cast.append(table)
    notes = [
        f"column {name!r} has different types across runs; read as String" for name in conflicts
    ]
    return pa.concat_tables(cast, promote_options="default"), notes
