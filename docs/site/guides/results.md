---
nav-order: 5
---
# Working with Results

Every run lands in its own directory under `results/runs/`, named by the
local time it started. `results list` also gives each run a short integer
ID, and every command that takes a run accepts either.

A run directory holds `manifest.json` (the metrics, configuration, tags,
timing and any warnings), the exported switch telemetry in
`timeseries.parquet`, whatever the run's OpenTelemetry collector received
under `telemetry/otel/`, and, with `--save-process-logs`, each rank's output.

The manifest also records what made the run. `environment.plugins` lists the
plugin packages installed at the time (name, version, whether it was an
editable install, and the `namespace` it declares, or `null`), and
`plugin_owners` maps each plugin namespace the run used to the package that
owns it. The owner is found from declarations first: the package that
declares the namespace, or the one whose declared namespace the name lies
under. A namespace starting `fabricgym.` is owned by `fabricgym`. Failing
both, the owner is the distribution of the installed workload that registers
that name, which is how workloads that ship with FabricGym itself under
another vendor are owned by `fabricgym`. The owner
is `null` when none of these applies, so the package is unknown; it is
recorded rather than left out.

Owners found from declarations are canonical package names (lowercase,
runs of `-`, `_` and `.` written as `-`), while `environment.plugins[].name`
is the distribution's own name. Normalize both before comparing them.
FabricGym is never listed in `environment.plugins`; its version is
`environment.fabricgym_version`. Runs made before this was added have no
`plugin_owners` key at all.

## Finding runs

- `bin/fabricgym results list` lists recent runs. `-n` lists more, and
  `--json` prints them for scripts.
- `bin/fabricgym results latest` shows the newest run in detail.
- `bin/fabricgym results show <run-id>` shows one run in detail; `--json`
  prints it for scripts.
- `bin/fabricgym results path <run-id>` prints the run's directory.

### Tags

Tags you pass with `run --tags` are how runs are found again. Filters take
an operator suffix: `__gte`, `__lte`, `__gt`, `__lt`, `__in`, `__contains`
and `__exists`, with `=` for equality.

- `bin/fabricgym results query -t phase=baseline -t message_size__gte=1024`
  finds the baseline runs with messages of at least 1024 bytes.
- `bin/fabricgym results query -t workload=traffic --with-prometheus` finds
  only the `traffic` runs that have switch telemetry.
- `bin/fabricgym results retag <run-id> -t cc=dcqcn` adds or changes a tag
  after the fact.

`retag` merges by default; `--replace` replaces every tag. See the
[`results` commands](../cli/results.md) for the rest.

### Protecting and cleaning

Keep reference runs safe from bulk deletion:

```bash
bin/fabricgym results protect <run-id>
```

`bin/fabricgym results clean` deletes every unprotected run; `--all`
deletes the protected ones too.

## Reports

A report is addressed by an id such as `fabricgym.workload_diagnostics`. Run
either command below with no id to list the reports this installation has;
an installed plugin can add its own through the
[Reports Seam](../seams/reports.md).

- `bin/fabricgym results generate` lists the registered reports.
- `bin/fabricgym results explain fabricgym.workload_diagnostics` shows what the
  report needs, judges and reads. It needs no run.
- `bin/fabricgym results check fabricgym.workload_diagnostics <run-id>` judges a
  run against the report's acceptance criteria.
- `bin/fabricgym results generate fabricgym.workload_diagnostics --id 194,168`
  renders the report over chosen runs.
- `bin/fabricgym results generate fabricgym.workload_diagnostics -t phase=baseline`
  renders it over the runs a tag selects.

[`results generate`](../cli/results.md#results-generate) writes
`<report-id>.html`, with the id's dots turned into dashes, plus a
`.sidecar.json` into `--output-dir` (`report_output/` by default), so several
reports can share one directory. It selects runs by `--id`, by `-t` tag
filters (as `results query` takes them), or by `-m` manifest paths.
`--static` draws PNG images instead of interactive charts.

`run --generate-report` renders one report at the end of a run: the one
`--report <id>` names, or `reporting.default_report` from the configuration.
That setting is unset by default, so with neither the command stops before
the workload runs and lists the installed report ids.

[`results explain`](../cli/results.md#results-explain) reads only the
report. It prints the report's requirements, acceptance criteria, sections
and charts, and the columns each chart reads, so you can see what a run must
carry before you run it.

[`results check`](../cli/results.md#results-check) reports two different
things, and the difference matters:

- A **refusal** means the report does not apply to the run at all, say
  because its manifest records no sweep. There is nothing to judge.
- A failed **criterion** means the run was judged and fell short. The report
  still renders, with the verdict in its Acceptance Summary.

It exits 0 when no criterion failed, and 1 when the report refused the run or
a criterion failed.

## Viewers

Viewers and dashboards are separate tools that read the results root through
FabricGym's public API.

## Plugin artifacts

A plugin workload that publishes grouped metrics can be diffed run against
run:

```bash
bin/fabricgym artifacts diff <run-a> <run-b> --metric <metric>
```

`bin/fabricgym artifacts diff <run-a> --list-extras` lists the extra
grouping columns the workload declares.
