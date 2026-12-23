---
nav-order: 9
---
# The Runs Workspace

The runs workspace is the data layer under any results viewer: a catalog of
the runs in a results tree, one SQL workspace that gives every run the same
four schemas (`otel`, `run`, `source`, `role`) whatever its workload, a guard
that admits only one read-only `SELECT` to it, and the `Panel` type that
declares a chart or a runs column as one parameterised query. It reads run
directories, live or finished, and never writes to one.

Core ships the data layer and no viewer. A viewer reads it through the public
`fabricgym.runs` and `fabricgym.reporting` namespaces of the
[API Reference](../../reference/index.md). For writing a panel, see the
[Panels Seam](../../seams/panels.md).

## How it works {#how-it-works}

**Seam:** a results root in, Arrow tables out.
[open_query_service][fabricgym.runs.open_query_service] returns a
[QueryService][fabricgym.runs.QueryService]; `entries()` lists runs,
`describe()` lists tables, `query(sql, params, run_ids=...)` runs guarded SQL.

| Part | Module (under `fabricgym/_reporting/`) | Owns |
|---|---|---|
| Catalog | `workspace/catalog.py` | which directories are runs, and each one's state |
| Workspace | `workspace/workspace.py` | the four schemas, lazy tables, per-run caches, `describe` |
| `run.*` tables | `workspace/run_tables.py` | `run.runs`, `run.timeseries`, `run.artifacts_<kind>` |
| `source.*`, `role.*` | `workspace/registry_tables.py` | one run's sources and roles, through the report registry |
| Guard | `workspace/guard.py` | admits one read-only `SELECT`; wraps it with the row cap and timeout; refuses a call in any table position of chDB's parse |
| Query service | `workspace/query.py`, `workspace/service.py` | the single worker thread and its chDB session |
| Panels | `panels.py`, `panels_core.py`, `fabricgym/_domain/panels.py` | the type, discovery, eligibility, execution, core's panels |
| Provenance | `workspace/provenance.py`, `fabricgym/_infrastructure/plugin_packages.py` | which package owned a run's plugin data |

The SQL engine is chDB (embedded ClickHouse), pinned exactly in
`pyproject.toml`. It allows one live session per process, which is why there
is one worker.

## The catalog {#catalog}

**Seam:** a runs directory in, a list of [RunEntry][fabricgym.runs.RunEntry]
out, newest run id first (`scan()` in `catalog.py`).

The runs directory is always `<results root>/runs`. A subdirectory is a run
when it has a `manifest.json`, an `.in_progress.<run_id>` marker beside it, or
a `telemetry/otel/` directory. Anything else, and any name starting with `.`,
is not listed.

| State | Condition |
|---|---|
| `live` | an `.in_progress.<run_id>` marker whose owner is alive |
| `finished` | a `manifest.json` that parses to a JSON object |
| `incomplete` | neither, or a manifest that does not parse; `reason` says which |

- Liveness and manifest validity are imported from `_results`'
  run sweep, not re-derived, so a viewer and the sweep never disagree about a
  run.
- A live run has no manifest: the manifest, the timeseries export and the
  artifacts are written at run end. While it runs only its OTel part files
  grow, so live data is `otel.*` data.
- A run whose path contains `*`, `?`, `{` or `}` is listed with
  `queryable=False` and a reason, and left out of every view: chDB's `file()`
  reads those characters as a glob.
- `RunEntry.fingerprint` is `(run_id, state, manifest mtime)`. Every per-run
  cache in the workspace is keyed by it.

## The SQL workspace {#workspace}

Every table in every schema carries `run_id` as its first column, so one
query can address one run, several or all.

| Schema | Tables | Built |
|---|---|---|
| `otel` | the seven tables in `OTEL_DATA_TABLES` (five metric tables, `otel_logs`, `otel_traces`) | views, recreated on every request |
| `run` | `run.runs`, `run.timeseries` | `runs` reloaded when the scope or a fingerprint changes; `timeseries` a view, recreated on every request |
| `run` | `run.artifacts_<kind>` | lazily, all kinds together |
| `source`, `role` | `source.<publisher>_<stem>`, `role.<publisher>_<stem>` | lazily, each table on its own |

### `otel.*` {#otel-schema}

The same view builder as
[otel_sql_session][fabricgym.telemetry.otel_sql_session]
(`otel_table_ddl` in `fabricgym/_infrastructure/telemetry/otel/sql.py`), called
with `run_ids` so each row starts with `run_id`. See
[OTLP Collection](otel-collection.md) for the tables themselves.

- `otel_sql_session` builds its views without `run_id`. SQL written against a
  single run's session keeps running unchanged, and its `SELECT *` results do
  not gain a column. **To reverse:** pass `run_ids` there too.

### `run.*` {#run-schema}

Data as stored, readable for every run with no plugin installed.

| Table | One row per | From |
|---|---|---|
| `run.runs` | run, whatever its state | the catalog entry and its manifest |
| `run.timeseries` | sample | `timeseries.parquet` |
| `run.artifacts_<kind>` | CSV row | every trial's CSV artifact of that kind, unioned, with a `trial` column |

```python {caption="fabricgym/_reporting/workspace/run_tables.py" .illustrative}
TIMESERIES_STRUCTURE = (
    "metric String, timestamp Int64, value Nullable(Float64), node String, interface String, "
    "qdisc String, priority String, queue String"
)
```

- `run.runs` columns: `run_id`, `state`, `started`, `ended`, `duration_s`,
  `workload`, `fabric`, `descriptive_name`, `tags` (`Map(String, String)`),
  `git_sha`, `schema_version`, `reason`. For a live run the manifest fields
  are null and `started` is parsed from the run id.
- `run.timeseries` is the file as written, **not** the window-trimmed,
  node-filtered frame `RunDataLoader.timeseries()` returns. That frame is
  what `source.*` is for.
- A column an exporter adds to `timeseries.parquet` is invisible in SQL until
  it is added to `TIMESERIES_STRUCTURE`. A file missing some of the columns
  reads them as empty.
- Only `value` is nullable: a NaN sample is stored as a null, and a
  non-nullable column would read it as 0.
- Artifact CSV column types are inferred per kind. When two runs disagree on
  a column's type it is read as `String` and the table's note says so. A
  column with no value in any row loads as an all-NULL `Nullable(String)`.

### `source.*` and `role.*` {#registry-schemas}

For each finished run, every eligible source is built through its Python
builder, converted to Arrow, and loaded into a chDB `Memory` table. Every role
is resolved, adapted and validated the same way reports do it. Rows from all
runs in scope share one table. See [Reporting](reporting.md) for sources,
roles and eligibility.

- A role's provider is built inside the role's resolution, so a role table
  needs no source table.
- A builder or adapter that raises leaves that run out of that table. The
  build never aborts; the table's note lists the error per run.
- Live runs have none of these tables: builders need the manifest.
- Per-run results are cached by fingerprint, one table at a time, so a
  finished run's builder for a table runs once per manifest version.

## What one query does {#per-query}

Each `query()` call runs these steps on the worker thread:

1. Guard the SQL and wrap it ([The SQL guard](#sql-guard)). A refusal raises
   before the engine sees anything.
2. Parse the wrapped query with `EXPLAIN AST` and refuse a call in any table
   position ([Table positions](#table-positions)). Nothing is built or run
   for a refused query.
3. Snapshot the catalog for the run scope (`run_ids`, default all).
4. Recreate the file-backed views over the files present now. View DDL is
   cheap, and this is what keeps live runs current. Reload `run.runs` only if
   the scope or a fingerprint changed; that also drops lazy tables built for
   the previous scope.
5. Load the lazy tables the SQL names, and no others (`query_needs`).
6. Run the wrapped query with its parameters bound, and return Arrow.
7. If a part file vanished under a view (a run compacted its OTel parts
   mid-query), or the files backing the OTel views changed while the query
   ran, retry once against a fresh snapshot.
8. After any chDB error, run one throwaway `SELECT 1` before the session is
   used again. chDB 4.4 hands the first query after one that failed partway
   through reading a file (an unreadable Parquet part, for one) a corrupt
   Arrow result. Without the throwaway query, the next query's `EXPLAIN AST`
   would get that result, and its decode error would read as an engine crash
   and restart the session. If the throwaway query fails too, the session is
   restarted.

Which lazy tables a query names is read from the guarded SQL's code tokens,
never from strings or comments:

- a word starting `artifacts_` loads the artifact tables;
- `source.<name>` or `role.<name>` loads that table, compared
  case-insensitively; `source.` or `role.` followed by anything but a name
  loads every registry table;
- `system.` or `information_schema.` loads everything;
- a function that takes a table name as a string (`hasColumnInTable`,
  `joinGet`, `joinGetOrNull`, `pgTableIsVisible`) loads what its name
  arguments name when they are constant strings, and everything when one is
  computed or the call has an arity chDB does not document.

A string literal anywhere else names no table, so an ordinary telemetry filter
such as `LogAttributes['source']` or `LIKE 'artifacts_%'` builds nothing.
Matching over-includes on purpose: a stray match only builds more.

`describe()` runs no builder. A lazy table not yet built is listed from
metadata (eligible sources, spec schemas, CSV header lines) with
`TableInfo.pending` set.

## The SQL guard {#sql-guard}

**Seam:** a SQL string in; the same string without trailing `;`, or
`UnsafeQueryError` naming the rule broken (`guard_sql()` in `guard.py`).

Every SQL string, from a user or a panel, passes the guard before chDB sees
it. The workspace's own DDL does not.

### Why the engine's settings cannot do this {#why-not-readonly}

Verified on the pinned chDB:

- `readonly=1` also refuses reads through the workspace's own `file()`-backed
  views.
- `readonly=2` still runs `INSERT INTO FUNCTION file()`.
- A query-level `SETTINGS` clause can lift either.
- `session.query` runs every statement of a `;`-separated string.
- The engine cannot confine `file()` to a directory, so a path check is not
  available either.

So the guard is an allowlist lexer, backed by one check on the engine's own
parse ([Table positions](#table-positions)). Together they are the only layer
between user SQL and everything outside the workspace's tables. Treat every
change to either as security-sensitive.

### What it enforces {#guard-rules}

A query is admitted only when all of these hold:

- The first word is `SELECT` or `WITH`.
- No `;` appears except trailing ones, which are stripped.
- Neither `INTO` nor `SETTINGS` appears as a word: nothing writes a file and
  nothing lifts the service's timeout.
- Parentheses never close below zero and balance at the end.
- In chDB's parse of the wrapped query, every table position holds a table
  name or a subquery. A call there is refused whatever the function is
  called ([Table positions](#table-positions)).
- No `(` calls a table function, a dictionary function (including the
  `naiveBayesClassifier` family), an `ai*` function (each sends its text to
  an LLM provider), `getServerSetting` (its values include the engine's
  paths on the host, which a viewer of a shared workspace should not read),
  or a quoted identifier, whatever whitespace or comments sit between the
  name and the `(`. Names compare case-insensitively.
- The word `APPLY` does not appear, and `file`, the dictionary functions,
  the `ai*` functions and `getServerSetting` are not named at all, bare or
  quoted, except qualified (`t.file`) or as an alias (`AS file`). ClickHouse
  can call a function given by name alone, with no `(`.
- A quoted identifier contains no backslash.
- Strings, quoted identifiers and comments are all terminated.
- Outside strings, quoted identifiers and comments, only ASCII letters,
  digits, `_`, ASCII whitespace and a fixed punctuation set appear. `$`, `#`
  and `//` are refused, as is a `/*` inside a comment, and a sign pair
  directly after a word ending in `e` or `p` (`1e--`).

Why it is shaped this way:

- **Refuse the call, not its argument.** A path can be computed at run time
  (`concat`, a subquery), so inspecting a literal cannot hold. The workspace
  already exposes the results tree, so user SQL needs no file access.
- **Refuse what the lexer cannot read exactly as ClickHouse does.** Heredoc
  strings, `#` and `//` comments, nested comments, escapes inside quoted
  identifiers and some non-ASCII characters follow rules a small lexer would
  have to copy exactly. A disagreement about where a string or comment ends
  could hide a `;`. Refusing is the safe direction.
- **The name lists are frozen in `guard.py`**, so `guard_sql()` stays a pure
  function that needs no session.
- **Table positions come from the engine's parse, not a list of names.** A
  frozen list misses a table function that a platform's build or a chDB
  upgrade adds, so a call in a table position is refused by its position.

### Table positions {#table-positions}

**Seam:** chDB's `EXPLAIN AST` rows for the wrapped query in; nothing, or
`UnsafeQueryError` (`refuse_table_function_calls()` in `guard.py`, called by
the query service on the worker thread before any table is built).

Every `TableExpression` node in the parse is a table position: after `FROM`,
after any `JOIN`, after a comma in a table list, inside a parenthesised table
list, at any depth. Its first child is the table itself, and only a
`TableIdentifier` or a `Subquery` is admitted. A `Function` there (a table
function) or any other node is refused.

The lexer cannot find table positions on its own. A clause keyword can be an
identifier inside a FROM clause, and a parenthesised list that does not parse
as a subquery is read as a list of tables, so only the parser knows which
comma starts a table. Reading its output is safe against user text because
chDB prints a node's kind before any name or alias on the node's row, and the
service reads the rows as Arrow list items, so a newline in a name cannot
forge or hide a first child.

> [!WARNING]
> Upgrading chDB means regenerating `TABLE_FUNCTIONS`,
> `DICTIONARY_FUNCTIONS` and `AI_FUNCTIONS` from the new version's
> `system.table_functions` and `system.functions`, **on Linux**: the Linux
> build has table functions the macOS build lacks.
> `test_name_lists_match_the_pinned_chdb` fails until the lists match. Off
> Linux it checks only that `TABLE_FUNCTIONS` covers the build's own table
> functions, so CI on Linux is where an exact mismatch shows. A table
> function missing from the list is still refused in a table position when
> the service runs the query; the list keeps `guard_sql()` complete on its
> own and covers the scalar positions (`file`, `format`).

An admitted query runs wrapped:

```python {caption="fabricgym/_reporting/workspace/guard.py" .illustrative}
def wrap_for_execution(sql: str, *, row_cap: int, timeout_s: int) -> str:
    """The guarded query as a subquery, capped at ``row_cap + 1`` rows."""
    return (
        f"SELECT * FROM (\n{guard_sql(sql)}\n) LIMIT {row_cap + 1} "
        f"SETTINGS max_execution_time = {timeout_s}"
    )
```

Defaults are `timeout_s=30` and `row_cap=100_000`. The extra row is how
`QueryResult.truncated` is detected. Parameters (`{name:Type}`) are bound
through chDB's typed query parameters, never interpolated;
`bind_for_display` writes them in for showing a query only.

## Panels {#panels}

A [Panel][fabricgym.reporting.Panel] is a frozen model: one parameterised SQL
query, plus a chart spec (`kind="chart"`) or nothing (`kind="runs_column"`).
The contract, parameters and a worked example are on the
[Panels Seam](../../seams/panels.md) page. What that page leaves out:

- **Discovery.** `discover_panels` reads the `fabricgym.panels` entry-point
  group; core's own panels enter through it too
  (`core = "fabricgym._reporting.panels_core:PANELS"`). A failed load, a
  non-`Panel` value or a duplicate id is logged and skipped.
- **Core's panels** match OpenTelemetry semantic-convention metric names, not
  a workload, so they name no vendor: gauges on the GPU, RDMA, QP, NVLink and
  CPU tabs, ten cumulative InfiniBand and RoCE counters drawn as per-second
  rates on RDMA, and the Logs and Traces tables (each capped at 5,000 rows,
  newest first). Panels that know what a workload's own metrics mean belong to
  its plugin.
- **Counter rates.** A rate is the difference between consecutive buckets over
  their time apart. The first bucket of a series is dropped, and a decrease (a
  counter reset) reads as 0.
- **Tab order** (`tabs_for`): core's `GPU`, `RDMA`, `QP`, `NVLink`, `CPU`;
  then plugin tabs by publisher, then by registration order; then `Logs`,
  `Traces`. A tab with no eligible panel is not returned.
- **The window** is each run's first to latest OTel datapoint of any signal,
  falling back to `run.runs` timing. A live run with no end yet runs to now.
  `bucket` comes from the longest single run, so runs days apart keep about
  300 points each.
- **Failure is data.** `run_panel` returns a `PanelOutcome` with `error` set;
  it never raises for a query error. It raises `ValueError` only when caller
  parameters shadow `run_ids`, `start_ms`, `end_ms` or `bucket`.

### Eligibility {#eligibility}

A panel applies to a run when the run has every table and metric name in its
`requires`. One probe per run (`PROBE_SQL` in `panels.py`: the distinct
`MetricName`s across the five metric tables, plus the run's table list)
answers that for every panel.

- `ProbeCache` keeps a finished run's probe by fingerprint; live runs, and
  runs whose probe failed, are probed again each time.
- A probe fills a run's per-run cache only for the lazy tables some registered
  panel requires (`table_needs`), and loads no `Memory` table. Core's panels
  need only `otel.*`, so with core alone a probe runs no builder.
- A run whose OTel tables cannot be read gets a degraded probe: no metrics,
  `error` set, its window from `run.runs`. Its OTel panels are ineligible; the
  other runs are unaffected.
- A probe also reports a lazy table an earlier query happened to build, so
  `RunProbe.tables` depends on history for tables no panel requires.
  Eligibility does not.

## Errors {#errors}

`QueryService.query` raises `QueryError` with one of three kinds. A bad run
or a failed builder is not an error: it shows in the [catalog](#catalog) or in
a table's note ([`source.*` and `role.*`](#registry-schemas)).

| Condition | Behaviour |
|---|---|
| SQL that is not one admissible `SELECT` | `refused`, naming the rule, before chDB sees it |
| chDB rejects the query (a `Code:` error) | `refused`, with chDB's message |
| A lazy table's build failed, so chDB reports an unknown table | `refused`; the message appends "`<table>` could not be built:" and the recorded build error |
| The query runs past the timeout | `timeout`; the message names the limit and the first 200 characters of the query |
| Any other engine failure | `unavailable`; the session is replaced, and the next query rebuilds the workspace |
| The service is closed | `unavailable` |

## Plugin provenance {#plugin-provenance}

A run's plugin data (`artifacts.plugins`, `plugin_artifacts`) is named by
namespace, and a namespace says nothing about which package wrote it. The
manifest records that in two keys:

- **`environment.plugins`**: every installed distribution other than
  `fabricgym` that publishes an entry point in a `fabricgym.*` group, as
  `{name, version, editable}`, sorted by name, once per distribution. A
  distribution uninstalled between listing and version lookup is skipped.
- **`plugin_owners`** (top level): each namespace mapped to its owner. It
  covers every key of `artifacts.plugins` and the `<vendor>.<name>` prefix of
  every `plugin_artifacts` key; a key with fewer than three dot-segments is
  ignored.

The ownership rule:

```python {caption="fabricgym/_infrastructure/plugin_packages.py" .illustrative}
def namespace_owners(
    namespaces: Iterable[str], registry: WorkloadRegistry = default_registry
) -> dict[str, str | None]:
    return {
        ns: _CORE if ns.split(".", 1)[0] == _CORE else registry.distribution_of(ns)
        for ns in namespaces
    }
```

- A namespace whose first segment is `fabricgym` is owned by `"fabricgym"`.
- Any other namespace is owned by the distribution whose discovered workload
  has that qualified name. Built-in workloads under another vendor are discovered from core's own entry points, so their
  owner is `"fabricgym"` too.
- Otherwise the owner is `null`.

What `null` means, and what it does not:

- **`null` is "owner unknown", recorded on purpose** so a reader can tell it
  from "no such data". Only the workload registry remembers which
  distribution each definition came from. A namespace known only from a
  report, role, source or panel has no recorded owner. So does a workload
  registered by hand, or an entry point with no distribution metadata.
- **`plugin_owners: {}`** means provenance was recorded and the run has no
  plugin data.
- **No `plugin_owners` key** means the run predates provenance.
  [plugin_provenance][fabricgym.runs.plugin_provenance] returns `None` for it.
- Core never appears in `environment.plugins`; its version is
  `environment.fabricgym_version`.

Only the CLI discovers workloads before a run. A Python-API run
([trials.run][fabricgym.trials.run]) may not have, so when a namespace is
still unowned at run end the orchestrator discovers workloads and looks
again. A run with no unresolved namespace skips that, and never pays for
importing every plugin.

`installed_plugin_packages()` and `installed_namespaces()` describe the
current installation, so a caller can see what a run needed that is no longer
installed. `installed_namespaces()` includes core's own `fabricgym.*`
namespaces, among them `fabricgym.callback`, which has no entry point and is
registered by hand.

## Invariants {#invariants}

- The workspace never writes to a run directory.
- Every table carries `run_id` first.
- All SQL from outside the workspace passes `guard_sql`; only the workspace's
  own DDL bypasses it. Parameters are bound, never interpolated.
- One chDB session, touched only on the worker thread. Per-run caches are
  shared with it, so anything that reads them runs there too.
- A per-run cache entry is valid only for the fingerprint it was built at.
- One bad run, builder or panel costs only its own rows, table or card, never
  the listing or the query.

## Decisions {#decisions}

1. **A lexer allowlist guards user SQL, not the engine's read-only modes.**
   Why: [above](#why-not-readonly). Rejected: `readonly=1` and `readonly=2`. To reverse: a ClickHouse
   server with a read-only user profile, if one ever replaces chDB.
2. **The guard refuses table-function calls, not paths outside the results
   root.** Why: a path can be computed at run time, so a literal check cannot
   hold; the workspace already exposes the results tree, so user SQL needs no
   file access. The cost is that harmless generators are refused too. To
   reverse that part: admit pure generators (`numbers`, `zeros`) by name.
   A call in a table position is refused by its position in chDB's parse,
   not only by name, so a name missing from the frozen list is refused too.
   Rejected: a lexer that tracks FROM clauses, because a clause keyword can be
   an identifier there and a failed subquery parse is reread as a table list.
   The cost is one `EXPLAIN AST` per query on the worker. To reverse: none
   short of a ClickHouse server with a read-only profile.
3. **Every run in the same four schemas, not OTel only.** Why: a viewer's
   basics must not depend on one workload. Rejected: OTel tables through SQL
   and everything else as files, which is simpler but leaves runs without
   OTLP data unqueryable.
4. **`source.*` and `role.*` reuse the report registry.** Why: the column
   contract already exists; there is no second mapping to keep in step.
5. **`run_id` on workspace views only.** Why and reversal:
   [`otel.*`](#otel-schema).
6. **A panel is SQL plus a chart spec, published by entry point.** Why:
   plugins describe and core renders, as with reports; a panel is also the
   unit a customisable dashboard would be made of. Rejected: hard-coding one
   workload's panels in core.
7. **Eligibility by data, not by workload.** Why: a live run has no manifest,
   so its workload is not yet known; and data that follows the OTel
   conventions is not workload-specific. To reverse: add an optional workload
   filter to `Requires`.
8. **Live runs are read by re-querying, not pushed.** Why: one code path for
   every client; the collector's in-process subscriptions do not reach a
   separate viewer process. To reverse: server-sent events over the same
   queries.
9. **The workspace never writes to a run directory.** Why: the run directory
   is the durable record, and anything derived can be rebuilt. Deleting runs
   would need its own design.
10. **Lazy tables load only when a query names them.** Why: builders are the
    slow part, and most queries read `otel.*` or `run.runs`. The cost moved
    to the first query naming a registry table, which pays only for the
    tables it names.

## Known limitations {#limitations}

- **The guard over-rejects.** A few valid ClickHouse queries need rewriting:
  anything using `$`, `#`, `//`, `@ ^ ? & ~ \` or non-ASCII characters outside
  strings; a nested comment; `1e--`; any table function, including
  `numbers()`, `zeros()` and `values()` (use `system.numbers`); a scalar that
  shares a table function's name, such as `format()`; any function called by
  a quoted name; `APPLY`; and a column or alias named `file`, `dictGet…` or
  `ai…` unless qualified or right after `AS`.
- **One query at a time.** Queries queue on the single worker, so a slow
  ad-hoc query delays every other caller.
- **Only the SQL has a timeout.** Workspace builds and `describe()` have
  none, so a wedged builder blocks the worker. Memory is not capped per query.
- **Lazy-table metadata is approximate until a query builds the table.** A
  `pending` table shows no build errors. Columns without a spec are untyped,
  and a spec type can differ from the built one: an `int` column widened by
  NaN reads `Nullable(Float64)`, and an adapter may keep columns the role
  does not declare. A table whose builder yields no rows is listed but never
  built.
- **Each registry table's builder loads the run's timeseries afresh.**
  Building several tables in separate queries reads it once per table. A
  query that needs every registry table (a `system.` read) pays the whole
  build.
- **Live runs show only OTel data.** The rest appears when the manifest is
  written.
- **Run ids carry the producing host's local time, unzoned.** `run.runs`
  reads a manifest's zoned timestamps where there are any, but a live run's
  `started` comes from the id, read as UTC.
- **No authentication or multi-user model.** The layer assumes a caller that
  may read the whole results tree.

## Key files and tests {#key-files}

| Behaviour | Code | Pinned by |
|---|---|---|
| Run states, glob paths | `workspace/catalog.py` | `tests/unit/reporting/workspace/test_catalog.py` |
| Schemas, lazy loading, `describe` | `workspace/workspace.py` | `test_workspace.py`, `test_service_internals.py` |
| `run.*` tables | `workspace/run_tables.py` | `test_run_tables.py` |
| `source.*`, `role.*` | `workspace/registry_tables.py` | `test_registry_tables.py` |
| Guard rules | `workspace/guard.py` | `test_guard.py`, `test_guard_functions.py` |
| Table positions refused on chDB's parse | `workspace/guard.py`, `workspace/query.py` | `test_guard_table_positions.py` |
| Worker, retry, error kinds | `workspace/query.py` | `test_query.py` |
| Public surface | `fabricgym/runs.py` | `test_public_runs.py` |
| Panel type, registry, eligibility | `fabricgym/_domain/panels.py`, `panels.py` | `tests/unit/reporting/test_panels.py`, `test_panels_public.py` |
| Core panels conform and pass the guard | `panels_core.py` | `tests/unit/reporting/test_panels_core.py`, `test_guard_functions.py` |
| Provenance | `workspace/provenance.py`, `plugin_packages.py` | `tests/unit/reporting/test_provenance.py`, `tests/unit/infrastructure/test_plugin_packages.py` |

The workspace tests sit under `tests/unit/reporting/workspace/`.
[check_panel][fabricgym.reporting.check_panel] is the conformance helper a
plugin's own tests call; core runs it over every core panel. See
[Testing](../testing.md) for the suites.
