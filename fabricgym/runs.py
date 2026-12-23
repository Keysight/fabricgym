"""Runs: list the runs of a results root and query them with SQL.

Canonical import style: ``from fabricgym import runs``.

``open_query_service`` opens a SQL workspace over a results root's runs:
the ``otel``, ``run``, ``source`` and ``role`` schemas, queried with guarded
read-only SQL. ``QueryService.entries`` lists the
runs, and ``QueryService.describe`` the tables a query can name.

``plugin_provenance`` reads the plugin packages and namespace owners a run
recorded; ``installed_plugin_packages`` and ``installed_namespaces`` describe
the current installation to compare them with.

Design: https://keysight.github.io/fabricgym/contributing/design/runs-workspace.html
"""

from typing import TYPE_CHECKING

from fabricgym._lazy import ExportMap, lazy_exports

_QUERY = "fabricgym._reporting.workspace.query"
_CATALOG = "fabricgym._reporting.workspace.catalog"
_WORKSPACE = "fabricgym._reporting.workspace.workspace"
_RUN_TABLES = "fabricgym._reporting.workspace.run_tables"
_SERVICE = "fabricgym._reporting.workspace.service"
_PROVENANCE = "fabricgym._reporting.workspace.provenance"

_EXPORTS: ExportMap = {
    "OTEL_DATA_TABLES": _SERVICE,
    "ParamValue": _QUERY,
    "PluginPackage": _PROVENANCE,
    "PluginProvenance": _PROVENANCE,
    "QueryError": _QUERY,
    "QueryErrorKind": _QUERY,
    "QueryResult": _QUERY,
    "QueryService": _QUERY,
    "RunEntry": _CATALOG,
    "RunState": _CATALOG,
    "SCHEMAS": _WORKSPACE,
    "TableInfo": _WORKSPACE,
    "bind_for_display": _QUERY,
    "installed_namespaces": _PROVENANCE,
    "installed_plugin_packages": _PROVENANCE,
    "namespace_installed": _PROVENANCE,
    "open_query_service": _SERVICE,
    "plugin_provenance": _PROVENANCE,
    "run_name": _RUN_TABLES,
    "runs_dir": _SERVICE,
}
__all__ = sorted(_EXPORTS)
__getattr__, __dir__ = lazy_exports(globals(), _EXPORTS)

if TYPE_CHECKING:
    from fabricgym._reporting.workspace.catalog import RunEntry, RunState  # noqa: F401
    from fabricgym._reporting.workspace.provenance import (  # noqa: F401
        PluginPackage,
        PluginProvenance,
        installed_namespaces,
        installed_plugin_packages,
        namespace_installed,
        plugin_provenance,
    )
    from fabricgym._reporting.workspace.query import (  # noqa: F401
        ParamValue,
        QueryError,
        QueryErrorKind,
        QueryResult,
        QueryService,
        bind_for_display,
    )
    from fabricgym._reporting.workspace.run_tables import run_name  # noqa: F401
    from fabricgym._reporting.workspace.service import (  # noqa: F401
        OTEL_DATA_TABLES,
        open_query_service,
        runs_dir,
    )
    from fabricgym._reporting.workspace.workspace import SCHEMAS, TableInfo  # noqa: F401
