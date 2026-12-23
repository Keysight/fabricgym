# Reports Seam

A report is a value: a [Report][fabricgym.reporting.Report] holding
sections of charts, the requirements runs must meet, and acceptance
criteria. Hand it runs and it renders an HTML page plus a machine-readable
sidecar; ask it what it needs and it says so without any run. Core ships
`fabricgym.workload_diagnostics` and `fabricgym.link_failure`; you
publish more.

## What core calls, and when

A report is looked up by id wherever runs meet it:

| Where | What happens |
|---|---|
| `fabricgym results generate <id>` | renders it over the runs you select ([CLI](../cli/results.md#results-generate)) |
| `fabricgym results check <id> <run>` | judges a run against its criteria without rendering |
| `fabricgym results explain <id>` | prints its requirements, criteria, sections and the columns each chart reads; needs no run |
| `fabricgym run ... --generate-report --report <id>` | renders it after the run |
| a viewer | lists the reports that apply to a run, or renders them over the runs a user selects, through the same `check` and `generate` calls |
| `fabricgym experiment run` | renders the methodology's report once the experiment's plan is complete |

Every path goes through [check][fabricgym.reporting.check], and
[generate][fabricgym.reporting.generate] adds the rendering. The order is
part of the contract:

1. **Report-scoped requirements that read only the manifest.** An unmet one
   refuses the report before any table is built. This is what makes the
   viewer's "does this report apply?" cheap.
2. **Every source** a chart, requirement or criterion binds, per run. A
   builder that raises refuses the report, naming the source and the run.
3. **Section and chart requirements**, including those derived from what
   each chart reads. An unmet one **degrades**: the element shows the
   reason (or the source's placeholder) and the rest renders.
4. **Acceptance criteria.** Each is `pass`, `fail` or `unevaluable` (its
   input was missing, which never reads as a fabric defect). The verdict is
   `no_criteria` for a report that declares none.

Requirements are placed, and the list they are placed in sets their scope:
`Report(requires=...)` refuses, `Section(requires=...)` and
`Chart(requires=...)` degrade. Most need not be written at all: a chart
that reads `LATENCY.p99_us` already requires that source and that column.

## A minimal report

This report reads the pingmesh latency source built on the
[Sources Seam](sources.md) page.
The source and its handle are repeated here so the page stands alone; in a
plugin, the report module imports the handle.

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
    name="acme.pingmesh.latency", builder=build_latency, grain="trial"
)
LATENCY = reporting.source_handle(
    "acme.pingmesh.latency",
    ["pair", "p50_us", "p99_us", "trial"],
    empty="No pingmesh latency in this run.",
)
```

The report: one hand-written requirement, one section with one chart, and
one criterion.

```python {caption="acme_pingmesh/report.py"}
@reporting.requirement("the run was made by the pingmesh workload")
def made_by_pingmesh(run):
    workload = run.manifest.get("tags.workload")
    if workload != "pingmesh":
        return reporting.refuse(f"this is a {workload} run; the report reads pingmesh probes")


REPORT = reporting.Report(
    id="acme.pingmesh_latency",
    title="Pingmesh latency",
    requires=[made_by_pingmesh],
    criteria=[
        reporting.Criterion(
            "p99_bound",
            "every host pair's p99 latency is under 50 us",
            LATENCY.p99_us.max() < 50.0,
        )
    ],
    sections=[
        reporting.Section(
            "latency",
            "Latency",
            charts=[
                reporting.Chart(
                    "p99_by_pair",
                    reporting.BarSpec(
                        title="p99 latency by host pair",
                        source=LATENCY,
                        x=LATENCY.pair,
                        y=LATENCY.p99_us,
                        y_axis="p99 (us)",
                    ),
                    what="The 99th-percentile probe latency of each host pair.",
                    why="One slow pair points at one bad link or queue.",
                )
            ],
        )
    ],
)
```

Pieces worth knowing:

- [`@requirement`][fabricgym.reporting.requirement] turns a function over a
  run into a requirement; the statement is mandatory, so every requirement
  can be listed by `results explain`. It returns nothing (met),
  [refuse][fabricgym.reporting.refuse], `ok` or
  [finding][fabricgym.reporting.finding]. A **finding** is a stated result
  in the element's place ("no queue crossed the noise floor"), not a gap.
  `run.manifest.get("tags.workload")` walks a dotted path.
- `LATENCY.p99_us.max() < 50.0` builds the criterion's comparison. Writing
  `if LATENCY.p99_us.max() < 50:` raises at import instead of silently
  being true.
- A `Section` renders its charts once per run by default
  (`per_fabric=True`); `per_fabric=False` draws one chart over every run's
  rows together.
- Bind `role=` instead of `source=` to render against whichever installed
  source fills a vendor-neutral contract ([Roles Seam](roles.md)).

## Register it

```toml {caption="pyproject.toml"}
[project.entry-points."fabricgym.reports"]
pingmesh_latency = "acme_pingmesh.report:REPORT"
```

The value is a `Report`, or a list of them. Ids are unique across installed
packages; `fabricgym results generate` with no id lists them. Publish the
source the report reads through `fabricgym.sources` in the same package.

## Test it

[generate][fabricgym.reporting.generate] returns the verdict and every
criterion's value, so a test asserts on the same threshold the page shows.
[check][fabricgym.reporting.check] answers the same questions without
rendering. Build fixture runs with
[finished_run][fabricgym.testing.finished_run] and pass the source as
`extra_sources`, since the package is not installed in the test:

```python
from pathlib import Path

from fabricgym import testing


def pingmesh_run(base, run_id, p99):
    pairs = pd.DataFrame({"pair": ["h1-h2", "h1-h3"], "p50_us": [8.0, 9.0], "p99_us": p99})
    return reporting.StoredRun.from_dir(
        testing.finished_run(
            base, run_id,
            tags={"workload": "pingmesh", "fabric": "lab"},
            artifacts={"t0_latency": pairs},
        )
    )


def test_a_fast_fabric_passes(tmp_path):
    result = reporting.generate(
        REPORT, [pingmesh_run(tmp_path, "fast", [21.0, 34.0])],
        output_dir=tmp_path / "out", extra_sources=[LATENCY_SOURCE],
    )
    assert result.verdict == "pass"
    assert result.criteria[0].value == 34.0
    assert result.html_path.exists() and result.sidecar_path.exists()


def test_a_slow_pair_fails(tmp_path):
    result = reporting.check(
        REPORT, [pingmesh_run(tmp_path, "slow", [21.0, 71.0])], extra_sources=[LATENCY_SOURCE]
    )
    assert [c.status for c in result.criteria] == ["fail"]


def test_other_workloads_are_refused(tmp_path):
    run = reporting.StoredRun.from_dir(
        testing.finished_run(tmp_path, "iperf", tags={"workload": "traffic"})
    )
    result = reporting.check(REPORT, [run], extra_sources=[LATENCY_SOURCE])
    assert result.refusals == ["this is a traffic run; the report reads pingmesh probes"]


def test_missing_data_degrades_and_is_unevaluable(tmp_path):
    run = reporting.StoredRun.from_dir(
        testing.finished_run(tmp_path, "empty", tags={"workload": "pingmesh"})
    )
    result = reporting.check(REPORT, [run], extra_sources=[LATENCY_SOURCE])
    assert result.refusals == []
    assert [e.message for e in result.unmet] == ["No pingmesh latency in this run."]
    assert [c.status for c in result.criteria] == ["unevaluable"]


for name, test in [
    ("a", test_a_fast_fabric_passes),
    ("b", test_a_slow_pair_fails),
    ("c", test_other_workloads_are_refused),
    ("d", test_missing_data_degrades_and_is_unevaluable),
]:
    Path(name).mkdir()
    test(Path(name))
```

Before writing a test, `fabricgym results explain acme.pingmesh_latency`
shows what the report requires and which columns each chart reads.

## See also

- [Sources Seam](sources.md) and [Roles Seam](roles.md): the tables a report binds.
- [Methodologies Seam](methodologies.md): opening a report over an experiment's runs.
- The [Chart][fabricgym.reporting.Chart] and
  [Criterion][fabricgym.reporting.Criterion] reference, and the chart
  specs such as [BarSpec][fabricgym.reporting.BarSpec].
