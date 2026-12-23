"""Cross-run SQL over run-directory OTel tables, via chDB (the ``sql`` extra).

Views declare the schema's exact column types and the session runs in UTC:
real-world dashboard SQL needs both to run unchanged with rows
identical to ClickHouse's. Each ``otel.<table>`` view is a UNION over
only the runs that have files for that table; a table no run has is an empty
Memory table with the pinned types. ``otel_table_ddl`` builds those
statements and can prepend a ``run_id`` column (``run_ids``) for callers
that need to tell runs apart. Re-create the session after a run
compacts; a view built over live parts does not follow the rename. chDB
allows one live session per process: ``close()`` the previous one first."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from fabricgym._infrastructure.telemetry.otel.reader import otel_dir
from fabricgym._infrastructure.telemetry.otel.schema import DATA_TABLES, chdb_structure

# chDB's file() expands these as globs: a run directory containing one would
# silently read other files (or miss its own), so it is refused instead.
_GLOB_CHARS = frozenset("*?{}")


def quote_literal(text: str) -> str:
    """``text`` escaped for a ClickHouse single-quoted string literal."""
    return text.replace("\\", "\\\\").replace("'", "\\'")


def glob_chars_in(run_dir: Path | str) -> list[str]:
    """The chDB glob characters in ``run_dir``'s resolved OTel path, sorted."""
    return sorted(set(str(otel_dir(Path(run_dir)).resolve())) & _GLOB_CHARS)


def _check_no_glob_chars(run_dir: Path) -> None:
    found = glob_chars_in(run_dir)
    if found:
        path = str(otel_dir(run_dir).resolve())
        raise ValueError(
            f"run directory path {path!r} contains {' '.join(found)}, which chDB's "
            "file() treats as glob characters; move or rename the run directory"
        )


def otel_source(run_dir: Path | str, table: str) -> str | None:
    """The file or glob holding a run's rows for ``table``; None when it has none."""
    directory = otel_dir(Path(run_dir)).resolve()
    compacted = directory / f"{table}.parquet"
    if compacted.exists():
        return str(compacted)
    parts = directory / "parts" / table
    if any(parts.glob("part-*.parquet")):
        return f"{parts}/part-*.parquet"
    return None


def has_otel_table(run_dir: Path | str, table: str) -> bool:
    """Whether the run has rows on disk (compacted or live parts) for ``table``."""
    return otel_source(run_dir, table) is not None


def otel_table_ddl(
    database: str,
    table: str,
    run_dirs: Sequence[Path],
    *,
    run_ids: Sequence[str] | None = None,
) -> list[str]:
    """Statements that drop and recreate ``database.table`` over ``run_dirs``.

    Without ``run_ids`` the columns are exactly the pinned schema's, which is
    what ``otel_sql_session`` and the SQL query corpus rely on. With
    ``run_ids`` (one per run directory) every row starts with a ``run_id``
    column. A table no run has is an empty Memory table with the pinned types.
    Dropping first lets a rebuild turn that empty table into a view."""
    if run_ids is not None and len(run_ids) != len(run_dirs):
        raise ValueError("run_ids must match run_dirs one to one")
    structure = chdb_structure(table)
    selects = []
    for index, run_dir in enumerate(run_dirs):
        source = otel_source(run_dir, table)
        if source is None:
            continue
        prefix = f"'{quote_literal(run_ids[index])}' AS run_id, " if run_ids is not None else ""
        selects.append(
            f"SELECT {prefix}* FROM file('{quote_literal(source)}', Parquet, "
            f"'{quote_literal(structure)}')"
        )
    statements = [f"DROP TABLE IF EXISTS {database}.{table}"]
    if selects:
        statements.append(f"CREATE VIEW {database}.{table} AS {' UNION ALL '.join(selects)}")
    else:
        run_id_column = "run_id String, " if run_ids is not None else ""
        statements.append(
            f"CREATE TABLE {database}.{table} ({run_id_column}{structure}) ENGINE = Memory"
        )
    return statements


def otel_sql_session(run_dirs: Iterable[Path | str]) -> Any:
    """A chDB session with ``otel.<table>`` views over the given run directories.

    Raises ValueError for a run directory whose path holds a glob character
    (``*?{}``).

    Every pinned table appears as ``otel.<table>`` (``otel.otel_metrics_gauge``
    and so on), a union over the runs that have files for it, with the
    pinned column types and the session in UTC. There is no run id column;
    tell runs apart with ``ResourceAttributes['fabricgym.run.id']``, which
    each run's collector stamps on everything it receives. Build the session after a run compacts: a view over live parts
    does not follow the rename. chDB allows one live session per process,
    so ``close()`` it before opening another. Needs the ``sql`` extra.

    Example:
        ```python {.illustrative}
        from fabricgym.telemetry import otel_sql_session

        session = otel_sql_session([run_a, run_b])
        try:
            print(session.query(
                "SELECT MetricName, count() FROM otel.otel_metrics_gauge "
                "GROUP BY MetricName", "CSV"
            ))
        finally:
            session.close()
        ```

    Args:
        run_dirs: Run directories to query across. A directory with no OTel
            files contributes no rows.

    Returns:
        An open ``chdb.session.Session``; the caller closes it.

    Raises:
        ImportError: The ``sql`` extra (chDB) is not installed.

    Since: v1.0.0
    """
    dirs = [Path(d) for d in run_dirs]
    for d in dirs:
        _check_no_glob_chars(d)
    try:
        import chdb.session
    except ImportError as exc:  # pragma: no cover - exercised without the extra
        raise ImportError(
            "otel_sql_session needs the 'sql' extra: pip install 'fabricgym[sql]'"
        ) from exc
    session = chdb.session.Session()
    try:
        session.query("SET session_timezone = 'UTC'")
        session.query("CREATE DATABASE IF NOT EXISTS otel")
        for table in DATA_TABLES:
            for statement in otel_table_ddl("otel", table, dirs):
                session.query(statement)
    except BaseException:
        session.close()  # a half-built session would block the process's next one
        raise
    return session
