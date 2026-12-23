"""The public entry to the SQL workspace (``fabricgym.runs``): open a query service on a
results root, with the process-wide registries or exactly the specs given."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from fabricgym._infrastructure.telemetry.otel.schema import DATA_TABLES
from fabricgym._reporting.discovery import discover
from fabricgym._reporting.roles import RoleRegistry, RoleSpec, default_role_registry
from fabricgym._reporting.sources import SourceRegistry, SourceSpec
from fabricgym._reporting.tables import default_source_registry
from fabricgym._reporting.workspace.query import QueryService
from fabricgym._reporting.workspace.workspace import SqlWorkspace

OTEL_DATA_TABLES = DATA_TABLES
"""The names of the `otel` schema's data tables: the metric tables plus `otel_logs` and `otel_traces`.

Since: v1.0.0
"""


def runs_dir(results_root: Path) -> Path:
    """The directory holding a results root's run directories (`results_root / "runs"`).

    `QueryService.entries` and every query read from here. The directory must
    exist for `entries` and queries to read it; they raise `FileNotFoundError`
    otherwise.

    Args:
        results_root: A results root.

    Since: v1.0.0
    """
    return Path(results_root) / "runs"


def open_query_service(
    results_root: Path,
    *,
    sources: Iterable[SourceSpec] | None = None,
    roles: Iterable[RoleSpec] | None = None,
    timeout_s: int = 30,
    row_cap: int = 100_000,
) -> QueryService:
    """Open a query service over the runs of `results_root`.

    With `sources` or `roles` left as `None`, the process-wide registry is
    used, with installed plugins discovered. When given, a fresh registry holds
    exactly those specs and nothing is discovered; `()` means none. Call
    `close()` on the service when finished.

    Args:
        results_root: A results root; its runs live in `runs_dir(results_root)`.
        sources: The sources to register, or `None` for the installed ones.
        roles: The roles to register, or `None` for the installed ones.
        timeout_s: The per-query time limit, in seconds.
        row_cap: The most rows a query returns before the result is truncated.

    Returns:
        A [`QueryService`][fabricgym.runs.QueryService] the caller owns.

    Since: v1.0.0
    """
    if sources is None and roles is None:
        workspace = SqlWorkspace(runs_dir(results_root))
    else:
        if sources is None or roles is None:
            discover()  # the default registry stands in for the one not given
        source_registry = default_source_registry
        role_registry = default_role_registry
        if sources is not None:
            source_registry = SourceRegistry()
            for source in sources:
                source_registry.register(source)
        if roles is not None:
            role_registry = RoleRegistry()
            for role in roles:
                role_registry.register(role)
        workspace = SqlWorkspace(
            runs_dir(results_root), source_registry=source_registry, role_registry=role_registry
        )
    return QueryService(workspace, timeout_s=timeout_s, row_cap=row_cap)
