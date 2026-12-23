"""The ``source.*`` and ``role.*`` schemas: what the report registry resolves
for a finished run, through the same path reports use
(docs/site/contributing/design/runs-workspace.md#registry-schemas)."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field

import pandas as pd
import pyarrow as pa

from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.resolve import StoredRun, eligible_sources, resolve_binding
from fabricgym._reporting.roles import (
    RoleRegistry,
    UnknownRoleError,
    default_role_registry,
    resolve_role,
)
from fabricgym._reporting.sources import SourceRegistry, UnknownSourceError
from fabricgym._reporting.tables import default_source_registry
from fabricgym._reporting.workspace.catalog import RunEntry
from fabricgym._reporting.workspace.run_tables import sql_name


@dataclass(frozen=True)
class RegistryTables:
    sources: dict[str, pa.Table] = field(default_factory=dict)
    roles: dict[str, pa.Table] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    role_names: dict[str, str] = field(default_factory=dict)
    attempted: set[str] = field(default_factory=set)
    """Every ``source.<key>`` / ``role.<key>`` tried, whether it yielded a
    table, an error or nothing."""

    def merge(self, other: RegistryTables) -> None:
        """Take ``other``'s tables in: one run's results built over several calls."""
        self.sources.update(other.sources)
        self.roles.update(other.roles)
        self.errors.update(other.errors)
        self.role_names.update(other.role_names)
        self.attempted.update(other.attempted)


def registry_names(
    entry: RunEntry,
    *,
    source_registry: SourceRegistry = default_source_registry,
    role_registry: RoleRegistry = default_role_registry,
) -> list[str]:
    """Every table ``registry_tables`` may build for ``entry``, qualified
    (``source.<key>``, ``role.<key>``), with no builder run: the eligible
    sources, read from the manifest alone, and every registered role."""
    loader = (
        RunDataLoader.from_manifest(entry.manifest, entry.path)
        if entry.manifest is not None
        else RunDataLoader(entry.path)
    )
    names = eligible_sources(StoredRun(loader=loader), source_registry=source_registry, extra=[])
    return [f"source.{sql_name(n)}" for n in names] + [
        f"role.{sql_name(r)}" for r in role_registry.names()
    ]


def _to_arrow(frame: pd.DataFrame, run_id: str) -> pa.Table:
    frame = frame.reset_index(drop=True).copy()
    frame.insert(0, "run_id", run_id)
    try:
        return pa.Table.from_pandas(frame, preserve_index=False)
    except (pa.ArrowInvalid, pa.ArrowTypeError):
        for name in frame.columns[frame.dtypes.eq(object)]:
            frame[name] = frame[name].map(lambda v: None if v is None else str(v))
        return pa.Table.from_pandas(frame, preserve_index=False)


def registry_tables(
    entry: RunEntry,
    *,
    source_registry: SourceRegistry = default_source_registry,
    role_registry: RoleRegistry = default_role_registry,
    only: Collection[str] | None = None,
) -> RegistryTables:
    """Every eligible source and every resolvable role for one finished run,
    or just those ``only`` names (qualified as ``registry_names`` gives them,
    compared case-insensitively).

    A role's provider is built inside its resolution, so a role needs no
    source table. A builder or adapter that raises leaves that table out and
    records the error under ``source.<name>`` / ``role.<name>``; the build
    never aborts.
    """
    wanted = None if only is None else {n.lower() for n in only}
    out = RegistryTables()
    run = StoredRun.from_dir(entry.path)
    names = eligible_sources(run, source_registry=source_registry, extra=[])
    for name in names:
        key = sql_name(name)
        if wanted is not None and f"source.{key}".lower() not in wanted:
            continue
        out.attempted.add(f"source.{key}")
        try:
            frame, _ = resolve_binding(
                name,
                run,
                kind="source",
                source_registry=source_registry,
                role_registry=role_registry,
                sources=names,
            )
        except Exception as exc:  # one broken builder costs only its own table
            out.errors[f"source.{key}"] = f"{type(exc).__name__}: {exc}"
            continue
        if frame is not None and len(frame.columns):
            out.sources[key] = _to_arrow(frame, entry.run_id)
    for role in role_registry.names():
        key = sql_name(role)
        if wanted is not None and f"role.{key}".lower() not in wanted:
            continue
        out.attempted.add(f"role.{key}")
        # Called directly (not through resolve_binding) because that drops
        # RoleResolution.adapter_error, which would make a raising adapter
        # look like "no data".
        try:
            resolution = resolve_role(
                role,
                run.loader,
                names,
                source_registry=source_registry,
                role_registry=role_registry,
            )
        except (UnknownRoleError, UnknownSourceError):
            continue
        except Exception as exc:  # ambiguous role, raising builder, ...
            out.errors[f"role.{key}"] = f"{type(exc).__name__}: {exc}"
            continue
        if resolution.adapter_error is not None:
            out.errors[f"role.{key}"] = resolution.adapter_error
            continue
        if resolution.violations:
            out.errors[f"role.{key}"] = "; ".join(v.detail for v in resolution.violations)
        frame = resolution.frame
        if frame is not None and len(frame.columns):
            out.roles[key] = _to_arrow(frame, entry.run_id)
            out.role_names[key] = role
    return out
