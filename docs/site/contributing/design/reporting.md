---
nav-order: 8
---
# Reporting

A report is a value that takes stored runs as input and declares what it
requires of them. This page is why the report layer is shaped that way:
requirements, sources and roles, acceptance criteria, and the authoring
layer on top. The code is `fabricgym/_reporting/`, published as
`fabricgym.reporting`.

For writing a report, source or role, see the
[Reports](../../seams/reports.md), [Sources](../../seams/sources.md) and
[Roles](../../seams/roles.md) seams; for generating one, see
[Working with Results](../../guides/results.md#reports).

## How it works {#how-it-works}

**Seam:** a [Report][fabricgym.reporting.Report] and a list of
[StoredRun][fabricgym.reporting.StoredRun] in; a `Compatibility` (from
[check][fabricgym.reporting.check]) or an HTML page plus a JSON sidecar
(from [generate][fabricgym.reporting.generate]) out. Both calls share one
resolution path. A report over N runs is the multi-fabric comparison in
general form; nothing in the model privileges N=1.

| Part | Module (under `fabricgym/_reporting/`) |
|---|---|
| `Report`, `Section`, `Chart`, `WorkloadSlot`, placement, derivation | `report.py`, `derive.py` |
| `Requirement`, `Outcome`, typed factories, `@requirement`, `any_run` | `requirements.py`, `authoring.py` |
| `SourceSpec`, `Need`; core's sources and handles | `sources.py`, `tables.py`, `handles.py` |
| `RoleSpec`, `RoleBinding`, role resolution | `roles.py` |
| Eligibility, resolution, `check()`, `applies()` | `resolve.py` |
| `Criterion`, bounds, comparisons | `criteria.py` |
| `generate()`, the verdict, the sidecar | `generate.py`, `sidecar.py` |
| HTML, tables, figures | `html.py`, `render/table_cells.py`, `render/chart_renderer.py` |
| Entry-point discovery; `results explain` text | `discovery.py`, `explain.py` |
| The core reports | `reports/workload_diagnostics.py`, `_methodologies/link_failure/report.py` |

Core ships two reports, registered through the same `fabricgym.reports`
entry-point group a plugin uses: `fabricgym.workload_diagnostics` (a
title and one `WorkloadSlot`) and `fabricgym.link_failure`. A report that
interprets a workload's results belongs to the plugin that produces them.

### The object model {#object-model}

- A `Chart`'s `id` is explicit because it is the HTML anchor and the
  figure-digest key, not a slug of the title. Its heading is the spec's
  title.
- **Binding is explicit.** A chart spec binds data through `role=` (a
  role, portable across providers, the default choice) or `source=` (a
  qualified source name, a deliberate provider coupling). Every qualified
  name is `publisher.stem`, and the field decides which registry is asked,
  so a source and a role may share a stem.
- A `WorkloadSlot` stands in for a workload plugin's own diagnostics. Its
  charts come from the run's `tags.workload` at generate time, so it
  contributes no derived requirements.
- The input is a *stored* run: `StoredRun.from_dir(path)` wraps the
  path-based `RunDataLoader`. `StoredRun.from_result` raises
  `NotImplementedError`: an in-process result without storage has no run
  directory or manifest. A caller that wants a report enables storage.

## Sources and roles {#sources-and-roles}

### Sources, grain and needs {#sources}

**Seam:** a run's `RunDataLoader` in, a DataFrame or `None` out.

A `SourceSpec` is a named builder with a `grain`, the roles it `provides`,
the tables it `needs` and its own validity `requirements`. Core registers
only what any run yields without a provider, besides the link-failure
methodology's own `fabricgym.link_failure.*` sources, all under `fabricgym.`:
`interface_rates`, `pfc_totals`, `fabric_summary`, and one source per
per-queue buffer counter: `queue_watermarks` (shared-buffer watermark),
`queue_total_watermarks` (whole-queue watermark) and `queue_occupancy`
(current occupancy).
Also `leaf_spine_bytes`: the bytes each leaf-spine interface sent per sample
interval, in both directions and over no other interface, registered through
the `fabricgym.sources` entry point.

A source that needs a table a provider fills (D12) declares it as a
`Need`, and a chart binds one table. An optional need that resolves to
nothing leaves its columns null, which a table renders as `—`. Core
registers no such source today: interpreting a workload's own results
belongs to the plugin that produces them, so the sources that join them
live there.

```python {caption="a plugin's source, illustrative" .illustrative}
reporting.SourceSpec(
    name="acme.pingmesh.summary",
    builder=build_summary,
    needs=[
        reporting.Need(
            name="fabricgym.pfc_totals", optional=True, on_missing="null_columns"
        ),
    ],
)
```

- A `Need` names its table by **full dotted name**, source or role. A
  match on the last segment alone would be ambiguous across publishers.
- Needs resolve one level deep: a needed provider is built without its own
  needs. Nothing declares a second level, and resolving transitively would
  need cycle detection.

### The run-set grain {#run-set}

| Grain | The builder gets | Built | Judged |
|---|---|---|---|
| `run` (default) | one run's loader | once per run | per run |
| `trial` | one run's loader | once per run; rows are per trial | per run |
| `run_set` | every run's loader, plus a `frame(loader, name)` callback | once per report | once |

- `trial` is a declaration about the frame's rows and is not checked;
  `run` and `trial` build and validate the same way.
- A `run_set` source exists for numbers that only mean something across
  runs, such as a run-to-run spread or a ratio against baseline runs. Each
  chart bound to it gets that one frame, not per-run frames concatenated.
- It cannot declare `needs` or `provides` (both resolve per run;
  `SourceSpec` raises `ValueError`). It composes per-run sources through
  the `frame` callback, which resolves them on the usual path with the
  usual eligibility.
- A binding that names a role resolves as the role, never as a run-set
  source.

> [!WARNING]
> **Eligibility is all-or-nothing.** A run-set source is built only when it
> is eligible for *every* run in the set. One run from another workload
> makes the source yield no frame for the whole report, and the charts
> bound to it show their placeholder.

```python {caption="fabricgym/_reporting/resolve.py, in build_run_set" .illustrative}
if not runs or any(spec.name not in sources_by_run.get(r.label, ()) for r in runs):
    return _Resolved(frame=None, violations=[])
```

### Roles: providers adapt, reports bind {#roles}

A `RoleSpec` is a contract (column names, dtypes, units, row grain), not
an alias. How a role is resolved for a run is on the
[Roles Seam](../../seams/roles.md#what-core-calls-and-when).

- Conformance failures are returned as data (`RoleResolution`), not
  raised, so one provider's drift degrades only the elements bound to its
  role.
- Two eligible sources claiming one role is an authoring conflict with no
  safe default: `AmbiguousRoleError`, and `check()` lets it through.
- An adapter should also *drop* every column outside the schema, so a
  chart cannot quietly bind a provider's own header and stop working
  against another provider.

What the role layer buys, stated narrowly:

- A declared schema turns provider drift into a stated, degradable
  requirement instead of a mysteriously empty chart.
- A report that names no provider: a second provider filling the role
  renders the existing charts unchanged, and one report can compare runs
  from different providers.
- It does **not** let a report move to a different role vocabulary
  without touching its charts. That needs role aliasing (D18).

### Eligible sources and discovery {#eligibility}

There is one registry per kind, each fed by its own entry-point group
(`fabricgym.reports`, `fabricgym.roles`, `fabricgym.sources`). A package
can publish roles and nothing else. Core's reports go through the entry
point; core's sources are registered by `tables.py` at import, because
they are not optional.

Which sources a run is offered is on the
[Sources Seam](../../seams/sources.md#what-core-calls-and-when); the rule
is `resolve.eligible_sources`. `check()`, `generate()`, `load_report()`
and `report_ids()` discover installed packages themselves. Discovery is
idempotent, and a plugin that fails to import, resolves to the wrong type
or repeats a registered name is logged and skipped.

## Requirements {#requirements}

### Derived and declared {#derived}

Data requirements are derived from each chart's bindings and the columns
its spec references (`derive.py`): axis, colour, value, row and column
fields, `value_range_columns`, confidence-interval and shading columns,
threshold styling, highlight flag and reason columns, `where` keys, both
tables of an `ExpandableTableSpec`, and column names parsed out of a
`ScatterSpec.label_template`. Per binding, `report.derive_requirements`
emits `source_available`, `columns_present`, and `schema_conforms` when
the binding is a role.

- Derivation never over-requires: derived columns cannot exceed what the
  charts reference. That is a narrow claim. The renderer also touches
  report-level infrastructure (the interface colour map, topology-name
  deduplication) that no chart binds to.
- Dtype, units, ordering and row grain cannot be inferred from a chart
  spec. They come from a role's schema.

### Evaluation kinds {#kinds}

`Requirement.kind` selects what `check` receives:

| Kind | Receives | Why it exists |
|---|---|---|
| `"run"` (default) | the run's loader | Manifest, raw telemetry, artifacts. The buffer-occupancy check needs it: the watermark builder returns nothing exactly when the interesting condition holds, so the check reads the raw peak. |
| `"source"` | the built frame, or `None` | Availability and column checks. |
| `"resolution"` | a `RoleResolution` | `schema_conforms` uses it to tell "adapter crashed", "frame drifted" and "no frame" apart. |

`binding` names which source or role a non-run requirement speaks about.
It is mandatory, because an `ExpandableTableSpec` binds two tables, and
parsing the statement to find out would make prose load-bearing.

### Finding versus unmet: three outcomes {#outcomes}

| Outcome | Renders | Counts as a gap |
|---|---|---|
| satisfied | the element | no |
| unmet | the reason, in the element's place (at report scope: refusal) | yes |
| finding | a stated result, in the element's place | **no** |

- The motivating case is a fabric whose buffers never crossed the
  congestion noise floor. That is the best outcome, and it must never read
  as missing data.
- Within one element a finding takes precedence over an unmet: the element
  has one slot, and the finding is the truer statement.
- Messages are parametrized, so the computed value (the observed peak)
  appears in the sentence.
- When several requirements of one element are unmet, the slot shows the
  most diagnostic: adapter error, then schema violation, then a failed
  predicate, then missing columns, then no frame. Every reason is kept in
  `ElementStatus.unmet_messages`.

A report's buffer-occupancy section can use all three. Switches
differ in which per-queue buffer counters they expose, so the collector
keeps each as its own metric and the section has one chart per counter:

- a `per_run` section requirement makes a run with none of them one note;
- each chart's requirement turns a counter the switch lacks, when another
  is present, into a finding naming what is charted instead;
- a counter below the noise floor is the quiet-buffer finding, worded for
  a snapshot when the counter is not a peak.

Rejected: a collector that maps whichever counter exists onto one metric.
It would hide which counter a chart was drawn from, and the two
watermarks measure different buffers.

### Scope, quantifier and unknown policy {#scope-from-placement}

The list a requirement is placed in fills its scope:

```python {caption="fabricgym/_reporting/report.py" .illustrative}
_ACCEPTED: dict[str, frozenset[str]] = {
    "report": frozenset({"report"}),
    "section": frozenset({"section", "per_run"}),
    "chart": frozenset({"chart", "per_run"}),
}
```

- `Report(requires=…)` gives `report` scope: unmet refuses generation
  (`ReportRefused`).
- A `per_run` requirement, and a chart-scoped one on a chart in a
  `per_fabric` section, is judged run by run and never combined.
- An explicit scope its placement does not accept raises
  `PlacementConflictError`. Authoring conflicts raise; registry questions
  degrade.
- `SourceSpec.requirements` is the one list that is not a placement, so an
  unscoped requirement there raises `UnplacedRequirementError`.
- The quantifier ranges over **satisfaction**: `all` (the default) needs
  every run, `any_run(...)` needs one. The fabric-health section gate is
  `any_run(requires_tiers(2, ...))`: shown when at least one run has tiers
  to compare, and each chart then degrades per run.
- Each typed factory takes `unknown=` as a required keyword. The
  authoring helper `requires_tiers` fixes it: a run with no topology
  artifact is satisfied. A hand-written `@requirement` records `unknown=None` and decides in its
  own branches. The objection is to *silent* fallbacks, not stated ones.

> [!NOTE]
> `Requirement.unknown` is declarative only: nothing reads the field. The
> policy takes effect because the factory captured it in `check`'s
> closure. A new factory must apply it there.

### Provider requirements are column-scoped {#column-scoped}

A provider declares validity against named columns on
`SourceSpec.requirements`, and `resolve._attach_source_requirements`
attaches each one only to charts that read at least one of those columns.
A requirement naming no columns applies to every chart bound to the
source.

- This is load-bearing. A provider whose latency columns are invalid on
  some runs suppresses only charts reading a latency column; a
  retransmission heatmap built from the same table keeps rendering. A
  source-wide requirement would suppress it on nearly every run.
- A requirement is attached when *any* run's provider declares it. If a
  run set mixed two providers filling one role, one provider's rule would
  judge the other's table. Nothing reaches that today, so nothing tests
  it.

### Empty sources and raising builders {#empty-and-raising}

- An empty or absent source is an unmet availability requirement, and its
  message is the chart's placeholder. That is one mechanism, not a
  parallel placeholder path.
- A builder that raises is wrapped in `SourceBuildError` and becomes a
  report-scoped refusal naming the source and the run.
- A known incomparability is declared as a report-scoped requirement, not
  raised in a builder, so it shows in `check()`. A report whose derivation
  would double-count a workload's figures refuses runs tagged with that
  workload this way.

## Acceptance criteria {#criteria}

A criterion is a declared judgment over run data: an id, a statement, the
value it reads (`FromSource` or `FromRole` plus an aggregation) and the
bound it must meet. Criteria are **not** requirements.

- A criterion whose input is missing is `unevaluable`, not `fail`, so
  absent telemetry never looks like a fabric defect. A column that is
  present but entirely null is also unevaluable whatever the aggregation:
  a `sum` of zero samples is a convention, not a measurement.
- The verdict is `fail` if any criterion failed, else `unevaluable` if any
  was, else `pass`. A report declaring no criteria has the verdict
  `"no_criteria"`: never a pass, and never `unevaluable`, which means a
  criterion could not be judged. Its page carries no verdict banner.
- Criteria evaluate per run by default (`per_run=True`), so the verdict
  names the failing run.
- `generate()` returns a `GenerateResult` carrying the verdict and every
  criterion's value and outcome, so a caller asserts on the same threshold
  the page renders.

## What check() and applies() cost {#cost}

`check()` skips rendering, and that is its only guaranteed saving.
Validity predicates and role conformance need built frames, so it is
roughly `generate()` minus figures and HTML. The cheap filter is ordering:
report-scoped `run` requirements read only the manifest and are judged
first, so they can refuse before any source is built. The full order is on
the [Reports Seam](../../seams/reports.md#what-core-calls-and-when).

`applies(report, runs)` is the cheap question: why the report does not
apply, or an empty list. It judges only report-scoped requirements and
builds only the bindings they name, never a chart's sources. `check()` can
still refuse a report `applies()` admits, when a chart source's builder
raises.

`Report.suggest`, optional, answers the next question: which other runs
would make the report apply. It gets the run's id and every finished run's
manifest by id, and returns run ids. It is a hint and decides nothing.
Core never calls `applies()` or `suggest`; they are there for a viewer
listing reports per run.

## What a generated report contains {#output}

In order: title and provenance (one run gets a field/value table; several
get one line naming every field they share and a table with a column per
field that differs), author prose, the acceptance summary, the sections,
then requirements and coverage, where findings appear as results, not
gaps.

Beside the page is a sidecar, `<stem>.sidecar.json`, with
`schema_version`, `report_id`, `title`, `verdict`, `criteria`, `findings`,
`unmet`, `provenance`, `requirements` and `figure_digest`. It is versioned
from its first release because an unenforced schema drifts.
`SIDECAR_SCHEMA_VERSION` is 2: version 2 records `"no_criteria"` where
version 1 recorded `"unevaluable"` for a report without criteria.

### Tables {#tables}

- A `TableSpec` renders as an HTML table: real text, autoescaped. The
  figure digest is still taken from the `go.Table` figure `render_chart`
  builds, so the sidecar does not move. Both renderers read cells from
  `render/table_cells.py`.
- `highlights` is a list of `HighlightSpec(column, flag, reason)`: a cell
  of `column` is marked where the row's `flag` column is truthy (a null
  reads as not flagged). One neutral colour, "look here", never good or
  bad. Red, yellow and green are `threshold_styling`.
- Flag and reason columns are derived requirements, and are not shown
  unless the spec also lists them. When any row has a reason, the table
  gains a final **Noted** column.
- Past `LONG_TABLE_ROWS` (15, in `html.py`) rows the table leads with a
  summary line and the flagged rows (or, with none, the first 15), with
  the whole table collapsed under "Show all N rows". Nothing is hidden.

## The authoring layer {#authoring}

The layer compiles down to the same `Requirement` and `Criterion`
objects; evaluation is unchanged.

- **`@requirement`** is D3's described escape hatch with less ceremony:
  the statement is mandatory. `ManifestView.has(path)` is true when the
  key is present even holding `None`. Structural checks depend on that: an
  absent field predates the schema and is fine, a present-but-wrong one
  refuses.
- **Handles are `str` subclasses** holding the qualified name, so they
  drop into `source=`. Attribute access returns a `ColumnRef` and raises
  at import for an unknown column; `handle.column(name)` reaches a column
  that collides with a `str` method.
- **Handles declare column names only.** Core sources register with no
  schema, because core builders' dtypes legitimately vary between runs.
  `test_core_source_handles.py` checks each core builder against its
  handle's columns.
- **`role(name)` has no column attributes**: a core report cannot import a
  plugin's role schema. Role columns stay strings, checked at `check()`.
- **Placeholders live on handles**, not `SourceSpec`, because
  `Report.requirements()` must not touch a registry. The order is
  `Chart(placeholder=…)`, the handle's `empty` text, "Data not
  available." Two handles for one name with different `empty` texts raise
  `ConflictingEmptyTextError`.
- **`Comparison.__bool__` raises**, so `if agg >= 5:` and a chained
  `0 < agg < 10` fail at import. `==` is not overloaded; write
  `bound=Equals(...)`.
- **[`results explain`](../../cli/results.md#results-explain)** uses only
  the `Report` value and the derivation, so it works before any plugin is
  installed. Derived requirements are not listed; the `reads` lines are
  what they derive from.
- **A report module carries a one-line docstring** and a comment only
  where a rule is not obvious, so an author copying one does not inherit
  design history as the expected density.

## Plugin artifacts: the plugin describes, core renders {#plugin-artifacts}

**Seam:** typed descriptors on a `WorkloadDefinition` in (`chart_specs`,
`diff_specs`); figures and deltas out. See
[Artifact descriptors](../../seams/workloads.md#plugin-artifact-descriptors).

- Plugins never supply callables and import no plotting code. Core can
  change rendering without coordinating plugin releases, and there are no
  `if workload == …` branches.
- When a chart cannot be expressed, add a spec variant to core. Do not let
  plugins draw.
- `WorkloadSlot` renders each run's workload's `chart_specs` per trial
  from `RunDataLoader.plugin_artifact_paths`. No specs or no artifacts
  renders the slot's placeholder.
- [`artifacts diff`](../../cli/artifacts.md#artifacts-diff) picks the
  first `DiffSpec` whose table has the `--metric` column, groups by
  `group_by` plus an optional `--by-extra` slug from `extra_groupings`,
  and emits per-group deltas.
- A misspelt column in a plugin spec fails at render time with the
  available columns named.

## Decisions {#decisions}

Code and tests cite these by number; keep the numbers stable.

- **D1.** A report is a standalone value that takes runs and declares its
  requirements on them.
- **D2.** Requirements are mostly derived from what the charts touch, with
  explicit declarations only where derivation cannot see the constraint.
  The vocabulary grows by writing reports, not up front.
- **D3.** Requirements are typed predicates plus a described escape hatch
  (`custom()`, `@requirement`), never bare callables, so every requirement
  can be listed and explained without being run.
- **D4.** Sources are registered, named builders. Core's tables go through
  the same registry. Resolution depends on *(runs, installed registries)*,
  not on the runs alone.
- **D5.** Unmet requirements are two-tier by refusal (report scope
  refuses, element scope degrades) and three-way by outcome.
- **D6.** A report carries acceptance criteria, separate from
  requirements, evaluated into both a rendered verdict and a programmatic
  result, so each threshold has one source of truth.
- **D7.** Roles are the vendor-independent binding: a named result
  contract with a schema. Roles are their own plugin surface.
- **D8.** Interim role vocabularies ship inside the workload plugin that
  fills them, as that plugin's native roles. FabricGym conforms to result
  contracts owned elsewhere and does not author them. When a standard for
  what a collective workload reports is final, a separate package carries
  its roles and no workload code. Rejected: a core-published role pack.
- **D9.** Role non-conformance degrades the bound elements; it does not
  fail the report.
- **D10.** Reports are named for their methodology and content, not for a
  draft specification's numbering.
- **D11.** Reporting and visualization are one package. Methodology
  acceptance lives in reports, not in a separate compliance validator.
- **D12.** Sources may consume roles through `needs`. A missing optional
  need yields null columns, not a failure.
- **D13.** Every evaluated requirement is explicitly scoped and
  quantified. The author places it and placement fills its scope.
- **D14.** Requirements come in separate evaluation kinds.
- **D15.** Provider validity requirements are column-scoped.
- **D16.** Methodology acceptance rules (enough message sizes, enough
  repetitions, positive JCT, bounded CV) are criteria, not requirements,
  so a short run is rendered and labelled, not refused.
- **D17.** Sources declare a grain.
- **D18.** Moving a report to another role vocabulary is a per-chart
  re-binding edit. Aliasing is not built.
- **D19.** A table's highlights are judged by its source, not by core. The
  source that builds the frame computes the flag, with the domain
  knowledge to say why. Core renders flags and never decides one, which
  keeps the renderer's rule that it makes no judgment.

### Why reports are Python, not JSON {#python-not-json}

A JSON report config with a Pydantic model, a loader and a
`--report-config` flag was built and rejected.

- Once reports are typed spec objects, the report is already config in all
  but file format.
- JSON's only gain is editing without a code change, which nobody needed.
- It would cost static type checking, a large file kept in sync with the
  source registry, and loader code.

### Report selection {#selection}

- `fabricgym run --generate-report` renders the report `--report` names,
  defaulting to `reporting.default_report` (unset by default).
  That is the caller choosing.
- A methodology names its own report (`Methodology.report`), and
  `experiment run` generates it over the experiment's runs. See
  [Methodologies](methodologies.md) and [Experiments](experiments.md).
- A test framework embedding FabricGym, such as sonic-mgmt, holds a
  `Report`, calls `generate()` on the stored runs it produced, and asserts
  on the returned criterion results. Thresholds are not duplicated in test
  code.

## Known limitations and not yet built {#not-yet-built}

| Not built | Build it when |
|---|---|
| Role aliasing across packs (D18). Its column mapping would be designed against a standard that does not exist yet. | Reports authored outside this repository exist, so re-binding their charts is no longer core's call. |
| A standalone role-pack distribution. The mechanism supports it. | A second provider needs roles without depending on the first provider's plugin. |
| A provider-side conformance test helper. | The first provider outside this repository. |
| Reports over unstored in-memory results (a manifest mapping, a timeseries frame and an artifact resolver behind `RunDataLoader`). | A caller wants a report without enabling storage. |
| Report selection for a plain `run`. | A plain run should pick its own report. No report-model change is expected. |
| Typed role columns. | A role pack that core may import. |
| Render-time enforcement of source schemas for core sources. | A schema or builder drift the core-handle test did not catch. |
| A visual cross-run diff, a delta chart per `DiffSpec` metric. Only the CLI diff exists. | Someone needs it. |

## Key files and tests {#key-files}

The code is the module table [above](#how-it-works). Tests are under
`tests/unit/reporting/`; see [Testing](../testing.md).

| Behaviour | Test |
|---|---|
| Placement, scope, derivation | `test_placement.py`, `test_report_types.py`, `test_derive.py` |
| Requirement factories, outcomes, `@requirement` | `test_requirements.py`, `test_authoring.py` |
| `check()` order, refusals, eligibility; `applies()` | `test_check.py`, `test_applies.py` |
| Sources, needs, the run-set grain | `test_sources.py`, `test_canonical_tables.py`, `test_run_set_grain.py` |
| Handles; core handles match builders | `test_handles.py`, `test_core_source_handles.py` |
| Roles and conformance | `test_roles.py`, `test_schema.py` |
| Criteria and comparisons | `test_criteria.py`, `test_criterion_comparisons.py` |
| Verdict, output files, sidecar | `test_generate.py`, `test_sidecar.py` |
| Table cells, long tables (D19) | `test_table_cells.py`, `test_data_table_html.py` |
| Buffer-occupancy outcomes | `test_buffer_occupancy_counters.py` |
| Workload slot | `test_workload_slot.py`, `test_workload_diagnostics_report.py` |
| Discovery | `test_discovery.py` |
| HTML escaping | `test_report_xss_parsed.py` |
