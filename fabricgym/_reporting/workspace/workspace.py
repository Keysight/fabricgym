"""The four-schema SQL workspace (docs/site/contributing/design/runs-workspace.md#workspace).

``build`` recreates the file-backed views (``otel.*``, ``run.timeseries``) on
every call, which keeps live runs current. It reloads ``run.runs`` only when
the set of runs in scope or their fingerprints change. The expensive Memory
tables load only when a query names them (``query_needs``), and only once per
scope: ``run.artifacts_*`` as one part (``"artifacts"``), and each
``source.<name>`` / ``role.<name>`` table on its own (``"registry"`` means
all of them). Per-run artifact tables, and per-run registry tables one by
one, are cached by fingerprint, so a finished run's builder for a table runs
once per manifest version. ``describe`` lists an unbuilt lazy table from
static metadata (eligible sources, spec schemas, CSV header lines), so the
SQL sidebar runs no builder."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc

from fabricgym._infrastructure.telemetry.otel.schema import DATA_TABLES
from fabricgym._infrastructure.telemetry.otel.sql import has_otel_table, otel_source, otel_table_ddl
from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.discovery import discover
from fabricgym._reporting.resolve import StoredRun, eligible_sources
from fabricgym._reporting.roles import RoleRegistry, default_role_registry
from fabricgym._reporting.schema import TableSchema
from fabricgym._reporting.sources import SourceRegistry, SourceSpec
from fabricgym._reporting.tables import TABLE_COLUMNS, default_source_registry
from fabricgym._reporting.workspace.catalog import RunEntry, scan
from fabricgym._reporting.workspace.guard import code_tokens
from fabricgym._reporting.workspace.registry_tables import (
    RegistryTables,
    registry_names,
    registry_tables,
)
from fabricgym._reporting.workspace.run_tables import (
    artifact_frames,
    artifact_headers,
    runs_table,
    sql_name,
    timeseries_ddl,
    unify_tables,
)

SCHEMAS = ("otel", "run", "source", "role")
"""The SQL schemas a query can name: `otel`, `run`, `source` and `role`.

Since: v1.0.0
"""
LAZY_PARTS = frozenset({"artifacts", "registry"})
"""The workspace parts built only on demand: ``run.artifacts_*`` and
``source.*``/``role.*``. A needs set (``query_needs``) holds these, or a
single registry table's lowercase qualified name (``"source.<name>"``)."""
_CATALOG_SCHEMAS = frozenset({"system", "information_schema"})
_REGISTRY_SCHEMAS = frozenset({"source", "role"})
# chDB functions that take a database or table name as a string (from
# ``system.functions``: syntax or description naming a table or database).
# getMaxTableNameLengthForDatabase is left out: it reads no table.
_NAME_TAKING_FUNCTIONS = frozenset(
    {"hascolumnintable", "joinget", "joingetornull", "pgtableisvisible"}
)
# What a built table reports for a spec column: pandas -> Arrow -> a chDB
# Memory table makes every column Nullable.
_SPEC_TYPES: dict[type, str] = {
    int: "Nullable(Int64)",
    float: "Nullable(Float64)",
    str: "Nullable(String)",
    bool: "Nullable(Bool)",
}
_RUN_ID = ("run_id", "Nullable(String)")
# Core sources carry no schema (their dtypes vary by run), but each builder
# shapes its frame with its TABLE_COLUMNS list, so the names are exact.
_CORE_COLUMNS = {f"fabricgym.{slug}": columns for slug, columns in TABLE_COLUMNS.items()}


def query_needs(sql: str) -> frozenset[str]:
    """The lazy tables guarded ``sql`` may read.

    In code: ``source.<name>`` or ``role.<name>`` needs that table (lowercase,
    as every registry need is); any word starting ``artifacts_`` needs the
    artifacts. A catalog read (``system.`` or ``information_schema.``) needs
    every part. A function that takes a table name as a string
    (``hasColumnInTable``, ``joinGet``, ...) needs what its arguments name
    when those name arguments are constant strings (``'source', 't'`` or
    ``'source.t'``), and every part when one is computed. Strings and
    comments elsewhere do not count: ``LogAttributes['source']`` names no
    table. Names compare case-insensitively and a stray match only
    over-builds, which is the safe direction."""
    tokens = code_tokens(sql, strings=True)
    needs: set[str] = set()
    for index, token in enumerate(tokens):
        if token.startswith("'"):
            continue
        word = token.lower()
        following = tokens[index + 1] if index + 1 < len(tokens) else ""
        if word.startswith("artifacts_"):
            needs.add("artifacts")
        elif following == "." and word in _REGISTRY_SCHEMAS:
            name = tokens[index + 2] if index + 2 < len(tokens) else ""
            needs.add(f"{word}.{name.lower()}" if _is_name(name) else "registry")
        elif following == "." and word in _CATALOG_SCHEMAS:
            return LAZY_PARTS
        elif following == "(" and word in _NAME_TAKING_FUNCTIONS:
            names = _name_arguments(word, tokens, index + 2)
            if names is None:
                return LAZY_PARTS
            needs.update(_named_by(names))
    return frozenset(needs)


def _is_name(token: str) -> bool:
    """A word or a quoted identifier's name, not punctuation or a string."""
    if not token or token.startswith("'"):
        return False
    return len(token) > 1 or token.isalnum() or token == "_"


def _call_arguments(tokens: Sequence[str], start: int) -> list[list[str]] | None:
    """A call's arguments from ``start`` (after its ``(``), each as its
    tokens, split at top-level commas; ``None`` if the call never closes."""
    arguments: list[list[str]] = [[]]
    depth = 0
    for token in tokens[start:]:
        if len(token) == 1 and token in "([{":
            depth += 1
        elif len(token) == 1 and token in ")]}":
            if depth == 0:
                return [] if arguments == [[]] else arguments
            depth -= 1
        if token == "," and depth == 0:
            arguments.append([])
        else:
            arguments[-1].append(token)
    return None


def _name_arguments(function: str, tokens: Sequence[str], start: int) -> list[str] | None:
    """The bodies of the arguments ``function`` reads a database or table
    name from, when each is a constant string; ``None`` when any is computed
    or the call has an arity chDB does not document."""
    arguments = _call_arguments(tokens, start)
    if arguments is None:
        return None
    if function == "hascolumnintable":  # ([host[, user[, password]],] db, table, column)
        if not 3 <= len(arguments) <= 6:
            return None
        names = arguments[-3:-1]
    elif arguments:  # joinGet, joinGetOrNull ('[db.]table', ...); pgTableIsVisible
        names = arguments[:1]
    else:
        return None
    if not all(len(a) == 1 and a[0].startswith("'") for a in names):
        return None
    return [a[0][1:] for a in names]


def _named_by(arguments: Sequence[str]) -> set[str]:
    """The lazy tables constant name arguments may name: a ``'db.table'``
    string, or a ``'db'`` followed by a ``'table'``."""
    needs: set[str] = set()
    lowered = [a.lower() for a in arguments]
    for index, text in enumerate(lowered):
        schema, dot, table = text.partition(".")
        following = lowered[index + 1] if index + 1 < len(lowered) else None
        if dot and schema in _REGISTRY_SCHEMAS:
            needs.add(text if table else "registry")
        elif dot and schema == "run" and table.startswith("artifacts_"):
            needs.add("artifacts")
        elif text in _REGISTRY_SCHEMAS:
            needs.add(f"{text}.{following}" if following else "registry")
        elif text == "run" and following is not None and following.startswith("artifacts_"):
            needs.add("artifacts")
    return needs


def needs_for_tables(names: Iterable[str]) -> frozenset[str]:
    """What holds the qualified table ``names``: each registry table by its
    lowercase name, ``"artifacts"`` for any ``run.artifacts_*``."""
    needs: set[str] = set()
    for name in names:
        schema, _, table = name.partition(".")
        if schema in _REGISTRY_SCHEMAS:
            needs.add(name.lower())
        elif schema == "run" and table.startswith("artifacts_"):
            needs.add("artifacts")
    return frozenset(needs)


def _registry_request(needs: Collection[str]) -> frozenset[str] | None:
    """The registry tables ``needs`` names (lowercase), or ``None`` for all."""
    if "registry" in needs:
        return None
    return frozenset(n.lower() for n in needs if n.partition(".")[0] in _REGISTRY_SCHEMAS)


def _is_registry_key(key: str) -> bool:
    return key == "registry" or key.partition(".")[0] in _REGISTRY_SCHEMAS


@dataclass(frozen=True)
class TableInfo:
    """One table the workspace offers: its schema, name, typed columns, note, units and grain.

    Listed by [`QueryService.describe`][fabricgym.runs.QueryService.describe].

    Since: v1.0.0
    """

    schema: str
    """The schema holding the table: one of `SCHEMAS`."""
    name: str
    """The table's name within its schema."""
    columns: list[tuple[str, str]]
    """Each column as `(name, type)`."""
    note: str | None = None
    """What the table holds or why it is incomplete, when there is something to say."""
    units: dict[str, str] = field(default_factory=dict)
    """The unit of each column that has one, by column name."""
    grain: str | None = None
    """What one row stands for, when the table states it."""
    pending: bool = False
    """Listed from metadata: the table is built on the first query naming
    it, so its columns may be partial or untyped (``""``) and its build
    errors are not known yet."""


def load_arrow(session: Any, name: str, table: pa.Table) -> None:
    """Replace ``name`` with a Memory table holding ``table``'s rows.

    A column with no values anywhere (an all-empty CSV column) has Arrow type
    null, which chDB cannot store (``Nullable(Nothing)``); it loads as an
    all-NULL ``Nullable(String)``, the type a conflicting column reads as."""
    for index, column in enumerate(table.schema):
        if pa.types.is_null(column.type):
            table = table.set_column(index, column.name, pc.cast(table.column(index), pa.string()))
    session.query(f"DROP TABLE IF EXISTS {name}")
    arrow_table = table  # noqa: F841 - chDB's Python() table function finds this local by name
    session.query(f"CREATE TABLE {name} ENGINE = Memory AS SELECT * FROM Python(arrow_table)")


class SqlWorkspace:
    def __init__(
        self,
        runs_dir: Path,
        *,
        source_registry: SourceRegistry = default_source_registry,
        role_registry: RoleRegistry = default_role_registry,
    ) -> None:
        self.runs_dir = Path(runs_dir)
        self._sources = source_registry
        self._roles = role_registry
        self._artifacts: dict[str, tuple[tuple, dict[str, pa.Table]]] = {}
        self._headers: dict[str, tuple[tuple, dict[str, list[str]]]] = {}
        # Per run: every registry table tried so far (RegistryTables.attempted).
        self._registry: dict[str, tuple[tuple, RegistryTables]] = {}
        self._universe: dict[str, tuple[tuple, list[str]]] = {}
        # Scope fingerprint each piece was last loaded for: "runs" (run.runs),
        # "artifacts", each registry table by qualified name ("source.<key>"),
        # and "registry" once all of them are. Cleared when the session is replaced.
        self._built: dict[str, tuple] = {}
        self._part_notes: dict[str, dict[str, list[str]]] = {}
        self._role_names: dict[str, str] = {}
        self._entries: list[RunEntry] = []  # the scope the last build made
        if source_registry is default_source_registry:
            discover()

    def snapshot(self, run_ids: Sequence[str] | None) -> list[RunEntry]:
        entries = scan(self.runs_dir)
        if run_ids is None:
            return entries
        wanted = set(run_ids)
        return [e for e in entries if e.run_id in wanted]

    def build(
        self,
        session: Any,
        entries: Sequence[RunEntry],
        *,
        needs: Collection[str] = LAZY_PARTS,
    ) -> None:
        """Make the workspace hold ``entries``. ``needs`` names the lazy parts
        or registry tables to load as well (default all)."""
        queryable = [e for e in entries if e.queryable]
        self._entries = list(entries)
        for schema in SCHEMAS:
            session.query(f"CREATE DATABASE IF NOT EXISTS {schema}")
        dirs = [e.path for e in queryable]
        ids = [e.run_id for e in queryable]
        for table in DATA_TABLES:
            for statement in otel_table_ddl("otel", table, dirs, run_ids=ids):
                session.query(statement)
        for statement in timeseries_ddl(queryable):
            session.query(statement)
        fingerprint = tuple(e.fingerprint for e in entries)
        if self._built.get("runs") != fingerprint:
            load_arrow(session, "run.runs", runs_table(entries))
            # A built lazy part holds the previous scope's rows: drop it now
            # rather than leave stale tables for system.* to see. (Every load
            # drops first, so a part a failed load left half-built is safe.)
            if "artifacts" in self._built:
                self._drop_artifacts(session)
            if any(_is_registry_key(k) for k in self._built):
                self._drop_registry(session)
            # Notes describe the old scope's tables; after a restart nothing
            # above dropped them.
            self._part_notes = {}
            self._role_names = {}
            self._built = {"runs": fingerprint}
        finished = [e for e in queryable if e.state == "finished"]
        if "artifacts" in needs and self._built.get("artifacts") != fingerprint:
            self._drop_artifacts(session)
            self._load_artifacts(session, finished)
            self._built["artifacts"] = fingerprint
        wanted = _registry_request(needs)
        if wanted is None and self._built.get("registry") != fingerprint:
            self._load_registry(session, finished, None, fingerprint)
            self._built["registry"] = fingerprint
        elif wanted:
            self._load_registry(session, finished, wanted, fingerprint)

    def cached_parts(self, entries: Sequence[RunEntry]) -> frozenset[str]:
        """The lazy parts, and the registry tables, whose per-run cache already
        holds every finished run in ``entries``: loading them runs no builder."""
        finished = [e for e in entries if e.queryable and e.state == "finished"]
        out: set[str] = set()
        artifacts = self._artifacts
        if all(e.run_id in artifacts and artifacts[e.run_id][0] == e.fingerprint for e in finished):
            out.add("artifacts")
        per_run: list[tuple[set[str], set[str] | None]] = []
        for entry in finished:
            hit = self._registry.get(entry.run_id)
            tried = hit[1].attempted if hit is not None and hit[0] == entry.fingerprint else set()
            try:
                universe: set[str] | None = set(self._registry_universe(entry))
            except Exception:  # the build notes a run it cannot read
                universe = None
            per_run.append((tried, universe))
        if all(universe is not None and universe <= tried for tried, universe in per_run):
            out.add("registry")
            return frozenset(out)
        tried_anywhere = set().union(*(tried for tried, _ in per_run))
        out.update(
            key.lower()
            for key in tried_anywhere
            if all(key in tried or (u is not None and key not in u) for tried, u in per_run)
        )
        return frozenset(out)

    @property
    def _notes(self) -> dict[str, list[str]]:
        merged: dict[str, list[str]] = {}
        for notes in self._part_notes.values():
            for key, texts in notes.items():
                merged.setdefault(key, []).extend(texts)
        return merged

    def build_notes(self, name: str) -> list[str]:
        """What the last build recorded about ``schema.table``: a failed build's
        error, or a fallback it applied. Empty when nothing was noted."""
        return list(self._notes.get(name, []))

    def _cached_artifacts(self, entry: RunEntry) -> dict[str, pa.Table]:
        hit = self._artifacts.get(entry.run_id)
        if hit is None or hit[0] != entry.fingerprint:
            hit = (entry.fingerprint, artifact_frames(entry))
            self._artifacts[entry.run_id] = hit
        return hit[1]

    def _cached_headers(self, entry: RunEntry) -> dict[str, list[str]]:
        hit = self._headers.get(entry.run_id)
        if hit is None or hit[0] != entry.fingerprint:
            hit = (entry.fingerprint, artifact_headers(entry))
            self._headers[entry.run_id] = hit
        return hit[1]

    def _registry_universe(self, entry: RunEntry) -> list[str]:
        """Every registry table ``entry`` may have, from its manifest alone."""
        hit = self._universe.get(entry.run_id)
        if hit is None or hit[0] != entry.fingerprint:
            names = registry_names(entry, source_registry=self._sources, role_registry=self._roles)
            hit = (entry.fingerprint, names)
            self._universe[entry.run_id] = hit
        return hit[1]

    def _cached_registry(self, entry: RunEntry, wanted: Collection[str] | None) -> RegistryTables:
        """``entry``'s registry tables with every ``wanted`` one (lowercase
        qualified names; ``None`` for all) tried, building only those not
        tried yet at this fingerprint. A build that raises caches nothing."""
        hit = self._registry.get(entry.run_id)
        if hit is None or hit[0] != entry.fingerprint:
            hit = (entry.fingerprint, RegistryTables())
            self._registry[entry.run_id] = hit
        tables = hit[1]
        missing = [
            name
            for name in self._registry_universe(entry)
            if name not in tables.attempted and (wanted is None or name.lower() in wanted)
        ]
        if missing:
            tables.merge(
                registry_tables(
                    entry, source_registry=self._sources, role_registry=self._roles, only=missing
                )
            )
        return tables

    def _note(self, part: str, key: str, text: str) -> None:
        texts = self._part_notes.setdefault(part, {}).setdefault(key, [])
        if text not in texts:  # a run-level failure recurs for every table asked of it
            texts.append(text)

    def _drop_artifacts(self, session: Any) -> None:
        for name in self._table_names(session, "run"):
            if name.startswith("artifacts_"):
                session.query(f"DROP TABLE run.{name}")
        self._part_notes.pop("artifacts", None)
        self._built.pop("artifacts", None)

    def _drop_registry(self, session: Any) -> None:
        for schema in _REGISTRY_SCHEMAS:
            session.query(f"DROP DATABASE IF EXISTS {schema}")
            session.query(f"CREATE DATABASE {schema}")
        self._part_notes.pop("registry", None)
        self._role_names = {}
        self._built = {k: v for k, v in self._built.items() if not _is_registry_key(k)}

    def _load_artifacts(self, session: Any, finished: Sequence[RunEntry]) -> None:
        grouped: dict[str, list[pa.Table]] = {}
        for entry in finished:
            # A bad artifact costs only this run its tables; the failure is
            # recorded per run and never cached as a success.
            try:
                for kind, table in self._cached_artifacts(entry).items():
                    grouped.setdefault(f"run.artifacts_{kind}", []).append(table)
            except Exception as exc:
                self._note(
                    "artifacts", "run.artifacts", f"{entry.run_id}: {type(exc).__name__}: {exc}"
                )
        self._load_grouped(session, "artifacts", grouped)

    def _load_registry(
        self,
        session: Any,
        finished: Sequence[RunEntry],
        wanted: Collection[str] | None,
        fingerprint: tuple,
    ) -> None:
        """Load the ``wanted`` registry tables (``None``: all) not loaded yet
        for this scope, each from every finished run's cached result."""
        grouped: dict[str, list[pa.Table]] = {}
        loading: set[str] = set()
        notes = self._part_notes.setdefault("registry", {})
        for entry in finished:
            try:
                tables = self._cached_registry(entry, wanted)
            except Exception as exc:
                self._note(
                    "registry", "source.registry", f"{entry.run_id}: {type(exc).__name__}: {exc}"
                )
                continue
            for key in sorted(tables.attempted):
                if wanted is not None and key.lower() not in wanted:
                    continue
                if self._built.get(key) == fingerprint:
                    continue  # already loaded for this scope
                if key not in loading:
                    loading.add(key)
                    notes.pop(key, None)  # rebuilt after a restart: replace, not repeat
                schema, _, name = key.partition(".")
                table = (tables.sources if schema == "source" else tables.roles).get(name)
                if table is not None:
                    grouped.setdefault(key, []).append(table)
                if key in tables.errors:
                    self._note("registry", key, f"{entry.run_id}: {tables.errors[key]}")
            self._role_names.update(tables.role_names)
        self._load_grouped(session, "registry", grouped)
        for key in loading:
            self._built[key] = fingerprint

    def _load_grouped(self, session: Any, part: str, grouped: Mapping[str, list[pa.Table]]) -> None:
        for name, parts in grouped.items():
            try:
                table, notes = unify_tables(parts)
                load_arrow(session, name, table)
            except Exception as exc:
                self._note(part, name, f"{type(exc).__name__}: {exc}")
                continue
            for note in notes:
                self._note(part, name, note)

    @staticmethod
    def _table_names(session: Any, database: str) -> list[str]:
        out = str(
            session.query(
                f"SELECT name FROM system.tables WHERE database = '{database}' FORMAT CSV"
            )
        )
        return [line.strip('"') for line in out.strip().splitlines() if line]

    def describe(self, session: Any) -> list[TableInfo]:
        """Every table in the scope the last ``build`` made. A built part is
        read from the session (real columns and build notes); an unbuilt lazy
        part is listed from metadata alone (``TableInfo.pending``)."""
        raw = str(
            session.query(
                "SELECT database, table, name, type FROM system.columns "
                "WHERE database IN ('otel', 'run', 'source', 'role') "
                "ORDER BY database, table, position FORMAT TSV"
            )
        )
        columns: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for line in raw.strip().splitlines():
            database, table, name, type_ = line.split("\t")
            columns.setdefault((database, table), []).append((name, type_))
        source_specs = {sql_name(n): self._sources.get(n) for n in self._sources.names()}
        infos = []
        for (database, table), cols in columns.items():
            infos.append(self._info(database, table, cols, source_specs))
        for key in self._notes:
            database, _, table = key.partition(".")
            if (database, table) not in columns:
                infos.append(self._info(database, table, [], source_specs))
        fingerprint = tuple(e.fingerprint for e in self._entries)
        finished = [e for e in self._entries if e.queryable and e.state == "finished"]
        if self._built.get("artifacts") != fingerprint:
            infos.extend(self._pending_artifacts(finished))
        if self._built.get("registry") != fingerprint:
            built = {k for k, v in self._built.items() if v == fingerprint and _is_registry_key(k)}
            infos.extend(self._pending_registry(finished, built))
        order = {s: i for i, s in enumerate(SCHEMAS)}
        return sorted(infos, key=lambda t: (order[t.schema], t.name))

    def _info(
        self,
        database: str,
        table: str,
        cols: list[tuple[str, str]],
        source_specs: Mapping[str, SourceSpec],
    ) -> TableInfo:
        units: dict[str, str] = {}
        grain: str | None = None
        if database == "source" and table in source_specs:
            spec = source_specs[table]
            grain = spec.grain
            units = _units(spec.schema)
        elif database == "role" and table in self._role_names:
            units, grain = self._role_meta(self._role_names[table])
        notes = self._notes.get(f"{database}.{table}")
        return TableInfo(
            schema=database,
            name=table,
            columns=cols,
            note="; ".join(notes) if notes else None,
            units=units,
            grain=grain,
        )

    def _role_meta(self, role: str) -> tuple[dict[str, str], str | None]:
        grains = {p.grain for p in self._sources.providing(role)}
        return _units(self._roles.get(role).schema), grains.pop() if len(grains) == 1 else None

    def _pending_artifacts(self, finished: Sequence[RunEntry]) -> list[TableInfo]:
        """``run.artifacts_*`` as ``artifact_frames`` would build them, from
        each CSV's header line: names only, ``run_id`` and ``trial`` typed."""
        kinds: dict[str, dict[str, None]] = {}
        for entry in finished:
            try:
                headers = self._cached_headers(entry)
            except Exception:  # the build reports a run it cannot read
                continue
            for kind, names in headers.items():
                kinds.setdefault(kind, {}).update(dict.fromkeys(names))
        typed = dict((_RUN_ID, ("trial", "Nullable(String)")))
        return [
            TableInfo(
                "run", f"artifacts_{kind}", [(n, typed.get(n, "")) for n in names], pending=True
            )
            for kind, names in kinds.items()
        ]

    def _pending_registry(
        self, finished: Sequence[RunEntry], built: Collection[str] = ()
    ) -> list[TableInfo]:
        """``source.*`` and ``role.*`` tables not in ``built`` (loaded for this
        scope, so ``describe`` reads them from the session) as
        ``registry_tables`` would build them, without calling a builder or
        adapter.

        A source is listed when it is eligible for any run in scope (the
        builder may still yield nothing). A role is listed when exactly one of
        a run's eligible sources provides it and that provider declares no
        needs, which are the cases ``resolve_role`` would build; two
        providers are the ``AmbiguousRoleError`` it would raise, and are
        noted per run as the build would note them."""
        sources: dict[str, SourceSpec] = {}
        roles: dict[str, str] = {}
        ambiguous: dict[str, list[str]] = {}
        for entry in finished:
            loader = (
                RunDataLoader.from_manifest(entry.manifest, entry.path)
                if entry.manifest is not None
                else RunDataLoader(entry.path)
            )
            try:
                names = eligible_sources(
                    StoredRun(loader=loader), source_registry=self._sources, extra=[]
                )
            except Exception:  # the build reports a run it cannot read
                continue
            specs = [self._sources.get(n) for n in names]
            sources.update((sql_name(s.name), s) for s in specs)
            for role in self._roles.names():
                providers = [s for s in specs if any(b.role == role for b in s.provides)]
                if len(providers) > 1:
                    ambiguous.setdefault(sql_name(role), []).append(
                        f"{entry.run_id}: AmbiguousRoleError: role {role!r} is provided by more "
                        f"than one eligible source: {', '.join(s.name for s in providers)}"
                    )
                elif providers and not providers[0].needs:
                    roles[sql_name(role)] = role
        infos = []
        for key, spec in sources.items():
            if f"source.{key}" in built:
                continue
            if spec.schema is not None:
                cols = [_RUN_ID, *_spec_columns(spec.schema)]
            else:
                cols = [_RUN_ID, *((c, "") for c in _CORE_COLUMNS.get(spec.name, []))]
            infos.append(
                TableInfo(
                    "source",
                    key,
                    cols,
                    units=_units(spec.schema),
                    grain=spec.grain,
                    pending=True,
                )
            )
        for key in [k for k in (*roles, *ambiguous) if f"role.{k}" in built]:
            roles.pop(key, None)  # the build's own table and notes stand
            ambiguous.pop(key, None)
        for key, role in roles.items():
            units, grain = self._role_meta(role)
            schema = self._roles.get(role).schema
            notes = ambiguous.pop(key, None)
            infos.append(
                TableInfo(
                    "role",
                    key,
                    [_RUN_ID, *_spec_columns(schema)],
                    note="; ".join(notes) if notes else None,
                    units=units,
                    grain=grain,
                    pending=True,
                )
            )
        for key, notes in ambiguous.items():  # no run could build it
            # Not pending: AmbiguousRoleError is raised before any builder
            # runs, so a build would yield exactly this, a note and no table.
            infos.append(TableInfo("role", key, [], note="; ".join(notes)))
        return infos

    def source_signature(self, entries: Sequence[RunEntry]) -> tuple:
        """Which file or glob backs each OTel view; changes when a run compacts."""
        return tuple(
            (e.run_id, t, otel_source(e.path, t))
            for e in entries
            if e.queryable
            for t in DATA_TABLES
        )

    def tables_for(self, entry: RunEntry, needs: Collection[str] = ()) -> frozenset[str]:
        """The tables ``entry`` has rows in, for panel eligibility.

        A lazy table is known from its per-run cache. ``needs`` names the
        parts or registry tables to fill that cache for first (a finished run
        only, as in ``build``); any other counts only if something already
        built it.
        No Memory table is loaded either way."""
        if not entry.queryable:
            return frozenset()
        if entry.state == "finished":
            wanted = _registry_request(needs)
            fills: list[Any] = []
            if "artifacts" in needs:
                fills.append(lambda: self._cached_artifacts(entry))
            if wanted is None or wanted:
                fills.append(lambda: self._cached_registry(entry, wanted))
            for fill in fills:
                try:
                    fill()
                except Exception:  # build() records why; here the run just lacks the tables
                    pass
        names = {"run.runs"}
        names.update(f"otel.{t}" for t in DATA_TABLES if has_otel_table(entry.path, t))
        if (entry.path / "timeseries.parquet").exists():
            names.add("run.timeseries")
        artifacts = self._artifacts.get(entry.run_id)
        if artifacts and artifacts[0] == entry.fingerprint:
            names.update(f"run.artifacts_{k}" for k in artifacts[1])
        registry = self._registry.get(entry.run_id)
        if registry and registry[0] == entry.fingerprint:
            names.update(f"source.{k}" for k in registry[1].sources)
            names.update(f"role.{k}" for k in registry[1].roles)
        return frozenset(names)


def _units(schema: TableSchema | None) -> dict[str, str]:
    return {c.name: c.unit for c in schema.columns if c.unit} if schema is not None else {}


def _spec_columns(schema: TableSchema) -> list[tuple[str, str]]:
    return [(c.name, _SPEC_TYPES.get(c.dtype, "")) for c in schema.columns if c.name != "run_id"]
