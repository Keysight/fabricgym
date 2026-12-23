# fabricgym/_reporting/workspace/query.py
"""One worker thread that owns the process's only chDB session
(docs/site/contributing/design/runs-workspace.md#per-query).

Every request rebuilds the workspace for its run scope on that thread, loading
only the lazy tables its SQL names (``query_needs``), then runs the guarded
query. A query that loses a race with compaction (a part file vanished under
a built view) is retried once against a fresh snapshot.
An error that isn't a ClickHouse error means the engine itself failed: the
session is replaced and the query fails as ``unavailable``."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Literal, TypeVar, Union

import pyarrow as pa

from fabricgym._infrastructure.telemetry.otel.sql import quote_literal
from fabricgym._reporting.workspace.catalog import RunEntry
from fabricgym._reporting.workspace.guard import (
    EXPLAIN_AST_PREFIX,
    UnsafeQueryError,
    refuse_table_function_calls,
    wrap_for_execution,
)
from fabricgym._reporting.workspace.workspace import SqlWorkspace, TableInfo, query_needs

ParamValue = Union[str, int, float, Sequence[str]]
"""A value bound to a `{name:Type}` placeholder in a query: a string, a number, or a list of strings.

Since: v1.0.0
"""
T = TypeVar("T")
_PARAM = re.compile(r"\{(\w+):[^{}]+\}")
SQL_IN_ERRORS = 200
_VANISHED = ("FILE_DOESNT_EXIST", "CANNOT_STAT", "CANNOT_OPEN_FILE", "No such file or directory")
_UNKNOWN_TABLE = re.compile(r"Unknown table expression identifier '([^']+)'")


QueryErrorKind = Literal["refused", "timeout", "unavailable"]
"""Why a query failed: `refused` (the read-only guard or the engine rejected the SQL), `timeout` (it ran past the time limit) or `unavailable` (the engine failed, or the service is closed).

Since: v1.0.0
"""


class QueryError(RuntimeError):
    """A query was refused or failed; `kind` says why.

    Raised by [`QueryService.query`][fabricgym.runs.QueryService.query] for SQL
    the read-only guard refuses, SQL the engine rejects, a query past its time
    limit, a failed engine, and a closed service.

    Since: v1.0.0
    """

    def __init__(self, message: str, kind: QueryErrorKind) -> None:
        super().__init__(message)
        self.kind: QueryErrorKind = kind
        """Why the query failed: see [`QueryErrorKind`][fabricgym.runs.QueryErrorKind]."""


@dataclass(frozen=True)
class QueryResult:
    """The rows a query returned (`table`), whether the row cap cut them (`truncated`) and the time taken.

    Returned by [`QueryService.query`][fabricgym.runs.QueryService.query].

    Since: v1.0.0
    """

    table: pa.Table
    """The rows, as an Arrow table."""
    truncated: bool
    """Whether the service's row cap cut the rows."""
    elapsed_s: float
    """How long the query took, in seconds."""


def _literal(value: ParamValue) -> str:
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(f"'{quote_literal(str(v))}'" for v in value) + "]"
    return str(value)


def encode_params(params: Mapping[str, ParamValue]) -> dict[str, str]:
    """chDB query parameters: arrays as ClickHouse array literals, scalars as text."""
    # chDB parses a String parameter in escaped format, so a backslash must be doubled
    # for the value to arrive verbatim; arrays already go through quote_literal.
    return {
        key: value.replace("\\", "\\\\") if isinstance(value, str) else _literal(value)
        for key, value in params.items()
    }


def bind_for_display(sql: str, params: Mapping[str, ParamValue]) -> str:
    """`sql` with bound parameters written in as literals, for showing the query.

    Only for display: a query is executed with its parameters bound, never
    with this text.

    Args:
        sql: SQL with `{name:Type}` placeholders.
        params: The values by placeholder name; a placeholder with no value is left as written.

    Returns:
        The SQL with each bound placeholder replaced by a literal.

    Since: v1.0.0
    """

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in params:
            return match.group(0)
        value = params[name]
        if isinstance(value, (list, tuple, int, float)):
            return _literal(value)
        return f"'{quote_literal(str(value))}'"

    return _PARAM.sub(replace, sql)


def _arrow_rows(raw: Any) -> list[str]:
    """The one string column of a chDB Arrow result, as a list of rows."""
    table = pa.ipc.open_file(pa.BufferReader(raw.bytes())).read_all()
    return [str(row) for row in table.column(0).to_pylist()]


def _timeout_message(sql: str, timeout_s: int) -> str:
    """The 504 text: the timeout and the start of the query (pages escape it)."""
    head = " ".join(sql.split())
    if len(head) > SQL_IN_ERRORS:
        head = head[:SQL_IN_ERRORS] + "…"
    return f"the query exceeded the {timeout_s} s timeout and was cancelled: {head}"


def new_session() -> Any:
    import chdb.session

    session = chdb.session.Session()
    session.query("SET session_timezone = 'UTC'")
    session.query("SET input_format_parquet_allow_missing_columns = 1")
    return session


class QueryService:
    """Lists and queries the runs of one results root through the SQL workspace.

    Open one with [`open_query_service`][fabricgym.runs.open_query_service]
    and `close()` it when done; constructing it directly is not part of the
    public API. `query(sql, params)` runs guarded, read-only SQL
    over the `otel`, `run`, `source` and `role` schemas; `entries()` lists the
    runs; `describe()` lists the tables.

    Since: v1.0.0
    """

    def __init__(
        self,
        workspace: SqlWorkspace,
        *,
        session_factory: Callable[[], Any] = new_session,
        timeout_s: int = 30,
        row_cap: int = 100_000,
    ) -> None:
        """Not public API: open a service with `fabricgym.runs.open_query_service`."""
        self._workspace = workspace
        self.timeout_s = int(timeout_s)
        """The per-query time limit, in seconds."""
        self.row_cap = int(row_cap)
        """The most rows a query returns before `truncated` is set."""
        self._factory = session_factory
        self._session: Any = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="chdb")
        self._closed = False

    def _submit(self, fn: Callable[..., T], *args: Any) -> T:
        if self._closed:
            raise QueryError("query service is closed", "unavailable")
        return self._executor.submit(fn, *args).result()

    def query(
        self,
        sql: str,
        params: Mapping[str, ParamValue] | None = None,
        *,
        run_ids: Sequence[str] | None = None,
    ) -> QueryResult:
        """Run read-only SQL and return its rows.

        Placeholders written `{name:Type}` take their values from `params`.

        Args:
            sql: The SQL; the guard refuses anything that writes.
            params: Values for the placeholders, by name.
            run_ids: Limit the runs the query sees to these; default all.

        Returns:
            The rows, capped at `row_cap`.

        Raises:
            QueryError: The SQL was refused or failed, timed out, or the service is closed.
        """
        return self._submit(self._run, sql, dict(params or {}), run_ids)

    def describe(self, run_ids: Sequence[str] | None = None) -> list[TableInfo]:
        """The tables a query can name for these runs, with their columns.

        Args:
            run_ids: Limit to these runs; default all.
        """
        return self._submit(self._describe, run_ids)

    def entries(self, run_ids: Sequence[str] | None = None) -> list[RunEntry]:
        """The runs in the results root, as they are on disk now.

        Args:
            run_ids: Limit to these runs; default all.
        """
        return self._workspace.snapshot(run_ids)

    def _tables_by_run(
        self, run_ids: Sequence[str], *, needs: Collection[str] = frozenset()
    ) -> dict[str, frozenset[str]]:
        """Not public API: core's eligibility probing (``panels.probe_runs``) uses it.

        Each run's tables. ``needs`` names the lazy parts and registry
        tables eligibility asks about (``needs_for_tables``); the others count
        only if already built."""
        return self._submit(self._tables_for, list(run_ids), frozenset(needs))

    def close(self) -> None:
        """Idempotent."""
        if self._closed:
            return
        self._executor.submit(self._reset).result()
        self._closed = True
        self._executor.shutdown(wait=True)

    # -- worker thread only ------------------------------------------------

    def _ensure(self) -> Any:
        if self._session is None:
            self._session = self._factory()
        return self._session

    def _reset(self) -> None:
        if self._session is not None:
            try:
                self._session.close()
            finally:
                self._session = None
                self._workspace._built = {}  # a new session holds no tables

    def _discard_stale_result(self, session: Any) -> None:
        """Run one throwaway query after chDB raised, so the next real one reads its own result.

        chDB 4.4 hands the first query after one that failed mid-read (an
        unreadable Parquet file, for one) a corrupt Arrow buffer. The next query
        is the EXPLAIN AST check, whose decode error would otherwise read as an
        engine crash and restart the session. If even this query fails, the
        session is reset.
        """
        try:
            session.query("SELECT 1", "Arrow")
        except Exception:
            self._reset()

    def _with_build_notes(self, message: str) -> str:
        """chDB's error, plus why a table it could not find failed to build: a
        lazy table whose build raised is never created, so chDB reports only
        UNKNOWN_TABLE and the cause would stay hidden in the sidebar note."""
        match = _UNKNOWN_TABLE.search(message)
        if match is None:
            return message
        notes = self._workspace.build_notes(match.group(1))
        if not notes:
            return message
        return f"{message}\n\n{match.group(1)} could not be built: {'; '.join(notes)}"

    def _run(
        self, sql: str, params: dict[str, ParamValue], run_ids: Sequence[str] | None
    ) -> QueryResult:
        try:
            wrapped = wrap_for_execution(sql, row_cap=self.row_cap, timeout_s=self.timeout_s)
            needs = query_needs(sql)
        except UnsafeQueryError as exc:
            raise QueryError(str(exc), "refused") from exc
        for attempt in (0, 1):
            session = self._ensure()
            entries = self._workspace.snapshot(run_ids)
            signature = self._workspace.source_signature(entries)
            try:
                # The engine's own parse decides what is a table position: before
                # the build, so a refused query costs no table loads.
                refuse_table_function_calls(
                    _arrow_rows(
                        session.query(
                            EXPLAIN_AST_PREFIX + wrapped, "Arrow", params=encode_params(params)
                        )
                    )
                )
                self._workspace.build(session, entries, needs=needs)
                started = time.monotonic()
                raw = session.query(wrapped, "Arrow", params=encode_params(params))
                elapsed = time.monotonic() - started
            except UnsafeQueryError as exc:
                raise QueryError(str(exc), "refused") from exc
            except Exception as exc:
                message = str(exc)
                if message.startswith("Code:"):
                    self._discard_stale_result(session)
                if attempt == 0 and any(marker in message for marker in _VANISHED):
                    continue
                if "TIMEOUT_EXCEEDED" in message:
                    raise QueryError(_timeout_message(sql, self.timeout_s), "timeout") from exc
                if message.startswith("Code:"):
                    raise QueryError(self._with_build_notes(message), "refused") from exc
                self._reset()
                raise QueryError(
                    f"the query engine failed and was restarted: {message}", "unavailable"
                ) from exc
            if attempt == 0 and self._workspace.source_signature(entries) != signature:
                continue  # a run compacted mid-query: its view may have read a vanished glob as empty
            table = pa.ipc.open_file(pa.BufferReader(raw.bytes())).read_all()
            truncated = table.num_rows > self.row_cap
            return QueryResult(
                table.slice(0, self.row_cap) if truncated else table, truncated, elapsed
            )
        raise AssertionError("unreachable")

    def _describe(self, run_ids: Sequence[str] | None) -> list[TableInfo]:
        # Only the lazy parts already cached for every run load here, which runs
        # no builder; the rest are listed from metadata and built on first query.
        session = self._ensure()
        entries = self._workspace.snapshot(run_ids)
        self._workspace.build(session, entries, needs=self._workspace.cached_parts(entries))
        return self._workspace.describe(session)

    def _tables_for(self, run_ids: list[str], needs: frozenset[str]) -> dict[str, frozenset[str]]:
        # On the worker thread because it shares the workspace's per-run caches.
        entries = self._workspace.snapshot(run_ids)
        return {e.run_id: self._workspace.tables_for(e, needs) for e in entries}
