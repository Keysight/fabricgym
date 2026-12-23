# Sources Seam

A source is a named builder that turns one run into a table. Reports bind
their charts and criteria to sources, and a viewer's SQL workspace
can load every eligible source as a table. Core's sources cover what any run
yields (`fabricgym.interface_rates`, `fabricgym.pfc_totals` and the
rest); a workload plugin publishes sources for the artifacts only it
writes. You publish a [SourceSpec][fabricgym.reporting.SourceSpec].

## What core calls, and when

Core calls the builder lazily, for one run at a time, only when something
needs its table:

- a report's chart, criterion or requirement binds it, during
  [check][fabricgym.reporting.check] and
  [generate][fabricgym.reporting.generate];
- a viewer's query or panel reads `source.<name>`, with the name's dots
  turned to underscores;
- another source names it in its `needs`.

The builder gets a [RunDataLoader][fabricgym.reporting.RunDataLoader] for
the run and returns a `pandas.DataFrame`, or `None` when the run has no
data for it. `None` and an empty frame are the same to a report: every
element bound to the source renders its placeholder. A builder that raises
does not crash the report: [check][fabricgym.reporting.check] turns it into
a refusal naming the source and the run.

**Eligibility.** A run is offered core's own `fabricgym.*` sources, the
sources its workload published, and any a report passes as
`extra_sources`. A source belongs to workload `pingmesh` when the dotted
segment before its stem is `pingmesh`: `acme.pingmesh.latency` and a bare
`pingmesh.latency` both do. So a run of another workload never builds your
source, and you keep a vendor prefix without reports having to know it.

The other fields shape how it is built and judged:

::: defs
`grain`
: `run` (one frame per run, the default), `trial` (the same, declaring
  that the frame has rows per trial; core does not check it, so the builder
  supplies them, as the example's `trial` column does), or `run_set` (one
  frame over every run of a report, for numbers that only mean something
  across runs, such as a run-to-run spread).

`needs`
: Other tables, each a [Need][fabricgym.reporting.Need] by full dotted name
  of a source or role, resolved first and passed to the builder as `needed=`. An
  optional need that resolves to nothing passes `None`, so the builder can
  emit null columns.

`provides`
: The roles this source fills ([Roles Seam](roles.md)).

`requirements`
: Validity rules that travel to every chart bound to this source, such as
  "latency is only meaningful when the probe was armed". Each states its
  own scope, since a source is not placed in a report.

`schema`
: A [TableSchema][fabricgym.reporting.TableSchema] each built frame is
  validated against. Leave it out unless the dtypes are stable across
  runs.
:::

## A minimal source

The pingmesh workload writes one CSV per trial,
`artifacts/<trial>_latency.csv`, with a row per host pair. The source
gathers them into one table with a `trial` column:

```python {caption="acme_pingmesh/sources.py"}
import pandas as pd

from fabricgym import reporting


def build_latency(loader):
    frames = []
    for trial in loader.plugin_artifact_paths("acme.pingmesh"):
        path = trial["files"].get("latency")
        if path:
            frame = reporting.read_artifact(loader.run_path / path)
            frames.append(frame.assign(trial=trial["tag"]))
    return pd.concat(frames, ignore_index=True) if frames else None


LATENCY_SOURCE = reporting.SourceSpec(
    name="acme.pingmesh.latency",
    builder=build_latency,
    grain="trial",
    description="One row per host pair per trial: probe latency percentiles.",
)

LATENCY = reporting.source_handle(
    "acme.pingmesh.latency",
    ["pair", "p50_us", "p99_us", "trial"],
    empty="No pingmesh latency in this run.",
)
```

`plugin_artifact_paths` reads the trial list from the manifest's
`artifacts.plugins` block when the workload declares one, and otherwise
finds every `artifacts/<tag>_<kind>.csv`. `read_artifact` picks the reader
by extension (CSV, Parquet, JSON or NDJSON).

The **handle** is what report authors import. It is a `str` holding the
source's name, so it drops into any `source=` field, and its attributes are
column references: `LATENCY.p99_us` works, and a misspelt column raises at
import, naming the columns there are. `empty` is the placeholder any chart
bound to the source shows when it has no data.

## Register it

```toml {caption="pyproject.toml"}
[project.entry-points."fabricgym.sources"]
pingmesh = "acme_pingmesh.sources:LATENCY_SOURCE"
```

The value is a `SourceSpec`, or a list of them. Names are unique across
installed packages.

## Test it

Build a fixture run with the artifact the workload writes, and call the
builder on it. Then bind the source to a one-chart report and ask
[check][fabricgym.reporting.check] whether the chart would render: that
runs the builder the way a report does, eligibility aside, because the
report passes the source as `extra_sources`.
[finished_run][fabricgym.testing.finished_run] writes the run directory:

```python
from pathlib import Path

from fabricgym import testing

PAIRS = pd.DataFrame(
    {"pair": ["h1-h2", "h1-h3"], "p50_us": [8.0, 9.5], "p99_us": [21.0, 34.0]}
)


def test_builder_reads_every_trial(tmp_path):
    run = testing.finished_run(
        tmp_path, "run-1",
        tags={"workload": "pingmesh", "fabric": "lab"},
        artifacts={"t0_latency": PAIRS, "t1_latency": PAIRS},
    )
    frame = build_latency(reporting.RunDataLoader(run))
    assert set(frame.columns) == set(LATENCY.columns)
    assert len(frame) == 4 and set(frame["trial"]) == {"t0", "t1"}


def test_a_run_without_artifacts_has_no_table(tmp_path):
    run = testing.finished_run(tmp_path, "run-2", tags={"workload": "pingmesh"})
    assert build_latency(reporting.RunDataLoader(run)) is None


def test_a_chart_bound_to_it_renders(tmp_path):
    run = testing.finished_run(
        tmp_path, "run-3", tags={"workload": "pingmesh"}, artifacts={"t0_latency": PAIRS}
    )
    report = reporting.Report(
        id="acme.source_check",
        title="Source check",
        sections=[
            reporting.Section("s", "Latency", charts=[
                reporting.Chart(
                    "p99",
                    reporting.BarSpec(title="p99", source=LATENCY, x=LATENCY.pair, y=LATENCY.p99_us),
                )
            ])
        ],
    )
    result = reporting.check(
        report, [reporting.StoredRun.from_dir(run)], extra_sources=[LATENCY_SOURCE]
    )
    assert result.refusals == [] and result.unmet == []


for name, test in [
    ("a", test_builder_reads_every_trial),
    ("b", test_a_run_without_artifacts_has_no_table),
    ("c", test_a_chart_bound_to_it_renders),
]:
    Path(name).mkdir()
    test(Path(name))
```

Once the package is installed, a viewer's SQL workspace lists the table for
a pingmesh run as `source.acme_pingmesh_latency`, which is a quick way to
look at what the builder made from a real run.

## See also

- [Reports Seam](reports.md): binding charts and criteria to this source.
- [Roles Seam](roles.md): publishing the same table under a vendor-neutral
  contract.
