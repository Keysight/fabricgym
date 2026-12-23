"""Reading run-directory OTel tables (compacted file, else live parts)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from fabricgym._infrastructure.telemetry.otel.schema import arrow_schema


def otel_dir(run_dir: Path) -> Path:
    return Path(run_dir) / "telemetry" / "otel"


def _read_once(directory: Path, table: str, schema: pa.Schema) -> pa.Table:
    compacted = directory / f"{table}.parquet"
    if compacted.exists():
        return pq.read_table(compacted, schema=schema)
    parts = sorted((directory / "parts" / table).glob("part-*.parquet"))
    result = (
        pa.concat_tables([pq.read_table(p, schema=schema) for p in parts])
        if parts
        else schema.empty_table()
    )
    # Compaction renames the compacted file into place BEFORE deleting parts,
    # so a compacted file appearing now means the parts listing may have been
    # partial (or empty) without raising.
    if compacted.exists():
        return pq.read_table(compacted, schema=schema)
    return result


def read_otel_table(run_dir: Path | str, table: str) -> pa.Table:
    """One table of a run, in the pinned schema.

    Uses ``<table>.parquet`` when the run has been compacted, else the live
    parts; never both (compaction briefly leaves both present). A read that
    loses a race with compaction's delete retries once, and a parts read that
    overlapped compaction is replaced by the compacted file.

    Safe on a finished run or one still collecting; a live read sees what has
    been decoded so far. For a single run in Python this is the direct
    route; for SQL across runs use [`otel_sql_session`][]. Attribute maps
    stay map columns; [`attribute_columns`][] flattens the keys you need.

    Args:
        run_dir: The run directory; tables live under its ``telemetry/otel/``.
        table: One of the pinned tables: ``otel_metrics_gauge``,
            ``otel_metrics_sum``, ``otel_metrics_histogram``,
            ``otel_metrics_exponential_histogram``, ``otel_metrics_summary``,
            ``otel_logs`` or ``otel_traces``.

    Returns:
        The rows, or an empty table with the pinned columns when the run has
        none for ``table``.

    Raises:
        KeyError: ``table`` is not one of the pinned tables.

    Since: v1.0.0
    """
    directory = otel_dir(Path(run_dir))
    schema = arrow_schema(table)
    try:
        return _read_once(directory, table, schema)
    except FileNotFoundError:
        return _read_once(directory, table, schema)


def attribute_columns(table: pa.Table, keys: Sequence[str], column: str = "Attributes") -> pa.Table:
    """Append one string column per key, looked up in the ``column`` map (null if absent).

    Turns the attribute maps of a [`read_otel_table`][] result into ordinary
    columns, ready to filter, group or convert to pandas.

    Example:
        ```python {.illustrative}
        from fabricgym.telemetry import attribute_columns, read_otel_table

        gauges = read_otel_table(run_dir, "otel_metrics_gauge")
        gauges = attribute_columns(gauges, ["gpu.index"])
        gauges = attribute_columns(gauges, ["host.name"], column="ResourceAttributes")
        ```

    Args:
        table: A table in the pinned schema, or any table with a
            string-to-string map column.
        keys: Attribute keys to extract; each becomes a column named exactly
            as the key, appended in this order.
        column: The map column to look keys up in: ``Attributes`` (the
            point's or record's own) or another map column such as
            ``ResourceAttributes``.

    Returns:
        A new table with the extra columns; the input is not changed.

    Since: v1.0.0
    """
    for key in keys:
        values = pc.map_lookup(table[column], pa.scalar(key, pa.string()), "first")
        table = table.append_column(key, values)
    return table
