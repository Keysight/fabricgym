---
nav-order: 6
---
# Experiments

A single `run` measures one workload once. A **methodology** is a named,
parameterised procedure of many runs: a sweep over failure locations, a
ladder of power caps, a set of baseline repeats. An **experiment** is one
named occasion of applying a methodology to a deployed fabric. You create it
once with `fabricgym experiment create`, which writes a record of what it
is and validates it; `fabricgym experiment run` then works out which runs
are still missing, runs them one at a time, checks the fabric between them
and, when the plan is complete, generates the methodology's report.

Every run an experiment makes carries the experiment's name as a tag, so you
can find the runs again and open the report over them without picking a dozen
run ids by hand.

## The installed methodologies

Methodologies are code: core ships one, and installed plugins add more. List
them:

```bash
bin/fabricgym methodology list
```

```text
fabricgym.link_failure  Link failure during a live collective (report fabricgym.link_failure)
  preset readme-demo: Cut one cable (README demo)
```

Each methodology is one line: its id, its title and the report it names.
Beneath it, an indented line per **preset**: a named starting point for an
experiment, which [Create an experiment](#create) uses.

To see what a methodology takes and what each preset sets, before creating
anything, show it:

```bash
bin/fabricgym methodology show fabricgym.link_failure
```

```text
fabricgym.link_failure  Link failure during a live collective (report fabricgym.link_failure)
defined in: .../fabricgym/_methodologies/link_failure/definition.py
required: []
defaults:
  cycles: 20
  steady_per_cycle: 5
  nbytes: 8G
  ...
presets:
- name: readme-demo
  title: Cut one cable (README demo)
  description: Caps every leaf-spine link at 1 Gbit, then cuts leaf1's link to spine2 ...
  fabric: examples/link-failure-clos.yaml
  params:
    nbytes: 250M
    inject_fraction: 0.2
    cycles: 5
    locations: ['leaf1:eth2->spine2']
  impairments:
  - name: cap-leaf1-eth1
    kind: clab-rate
    target: {node: leaf1, interface: eth1}
    params: {rate: 1gbit}
    trigger:
      anchor: {kind: run_start}
      tolerance: 1.0
  ...
```

`defined in` is the file the methodology and its presets are written in.
`--json` prints the same as one JSON object.

The rest of this page uses the built-in `fabricgym.link_failure`
methodology. It holds a ring of iperf3 flows across the fabric's hosts
(a synthetic collective), takes one leaf-spine link down inside a known
iteration, and scores the failure iteration against the steady ones. It
runs one step per leaf-spine link. It is virtual-first: it needs a
containerlab fabric, and its numbers describe TCP over Linux routers, not
RoCE (every run is tagged `transport: tcp-iperf3` so the two are never
confused).

To write a methodology of your own, see the
[Methodologies Seam](../seams/methodologies.md).

## Deploy the target

An experiment runs against a fabric that is already deployed; it never
deploys one itself. The link-failure methodology ships its own fabric, a
2-spine, 2-leaf Clos with eight hosts and fast BGP timers.

1. Build it:

   ```bash
   bin/fabricgym fabric build fabric/examples/link-failure-clos.yaml --output link-failure-clos
   ```

2. Deploy it:

   ```bash
   bin/fabricgym fabric deploy -t link-failure-clos -o link-failure-clos
   ```

## The README demo {#demo}

The link-failure methodology ships a preset, `readme-demo`, that cuts one
cable in the shipped Clos while a collective runs, and shows the job
slowing down. Four commands take it from nothing to a report:

```bash
bin/fabricgym fabric build fabric/examples/link-failure-clos.yaml --output link-failure-clos
bin/fabricgym fabric deploy -t link-failure-clos -o link-failure-clos
bin/fabricgym experiment create fabricgym.link_failure --preset readme-demo --name readme-demo --target link-failure-clos
bin/fabricgym experiment run readme-demo
```

The preset caps all eight leaf-spine interfaces at 1 Gbit, then takes
`leaf1`'s link to `spine2` down a fifth of the way into a collective, five
times. It takes about three minutes after the deploy. When the run
finishes, the report is in `reports/` in the experiment directory (see
[Reports over an experiment](#reports) and [Presets](#presets)).

## Create an experiment {#create}

The methodology says what *can* run; creating an experiment says what to run
now, on which fabric, under which name.

```bash
bin/fabricgym experiment create fabricgym.link_failure --name clos-2026-10 \
    --target link-failure-clos --param cycles=20
```

::: defs
`fabricgym.link_failure`
: The id of an installed methodology, as `methodology list` shows it.

`--name`
: Required. The experiment's name, written to every run as the `experiment`
  tag and how this experiment's runs are told apart from another's. Say what
  distinguishes the occasion, such as the rack or the month. It is a tag
  value: no commas, `=` or spaces, and nothing `--tags` would read back as a
  number or as true/false (`42` and `true` are refused). A name that already
  exists is refused.

`--target`
: A deployed fabric: a label, as `bin/fabricgym run --topology` resolves
  it, or a path. A bound but undeployed fabric is refused.

`--param`
: One of the methodology's own parameters, as `key=value`; repeat it for
  more. A nested parameter takes a dotted key. A parameter you leave out
  takes the methodology's default. The values are validated against the
  methodology's parameter model, and every error names its dotted path, such
  as `params.cycles`.

`--params`
: A file holding the methodology's parameters and nothing else, for a set
  too long for flags. Flags given with `--param` win over it.

`--preset`
: The name of one of the methodology's presets, as `methodology list`
  shows it. See [Presets](#presets).

`--impairments`
: A file of impairments applied to every run of the experiment. See
  [Impairments for every run](#record-impairments).

`--run-arg`
: Extra flags added to every workload step, such as `--fresh-telemetry`;
  repeat it for more. Never `--tags`: core passes the experiment's own tags,
  and a second `--tags` would replace them.

`--discard-on-failure`
: Remove the record if validation fails. See below.
:::

Nothing in the command says how to reach a host: that belongs to the site.
What the methodology needs from the target, such as which nodes are the GPU
hosts, it reads from the deployed topology.

### The experiment record

`create` writes the experiment's definition to `experiments/<name>/` in the
results tree, in `experiment.yaml`:

```yaml {caption="experiments/clos-2026-10/experiment.yaml"}
methodology: fabricgym.link_failure
experiment: clos-2026-10
target: link-failure-clos
params:
  cycles: 20                    # failure events per location
  steady_per_cycle: 5           # steady iterations before each failure
  nbytes: 8G                    # per flow per iteration
  inject_fraction: 0.5          # fault at this fraction of the steady JCT
  locations: []                 # e.g. [leaf1:eth1->spine1]; empty: every leaf-spine link
```

An experiment made from a preset or with `--impairments` also records them;
see below.

You do not write this file; the command does. It holds the definition and
nothing about progress: whether an experiment is running, failed or complete
is worked out from its runs. A relative path in a parameter is stored as an
absolute one, so running the experiment later from another directory finds
the same file.

`create` ends by printing the record's path, with a reminder that it can be
edited until the first run:

```text
record: <results>/experiments/clos-2026-10/experiment.yaml
  edit it before the first `run`, then `fabricgym experiment validate clos-2026-10`
```

`create` validates the record as `experiment validate` does. If validation
fails, the record is kept by default: edit the values in `experiment.yaml`
and run `validate` again until it passes. Pass `--discard-on-failure` to
remove the record instead, for a script that wants to report the error and
leave nothing behind.

Change the values before the first run. The first `run` freezes the record:
any sweep level written relatively, such as a percent of the board's range,
is replaced by the value it resolved to on your target, and the values you
gave are kept under `requested`. From then on `validate` and `run` refuse an
edited record, because a changed parameter can change which runs count (see
[Resume](#resume)). To change an experiment that has runs, create a new one
under a new name.

The steps an experiment launches use the same installation and the same
fabricgym version: if fabricgym is upgraded while an experiment runs, the
next step fails and says so, and running the experiment again continues it on
the new version. While an experiment runs, another `fabricgym experiment run`
or `fabricgym run` against the same installation is refused until it
finishes.

### Presets {#presets}

A preset is a named starting point that a methodology ships: some parameter
values, and optionally impairments for every run, written for a fabric the
methodology also ships. `methodology show` prints each one in full.
`--preset <name>` starts the record from it. A
parameter then takes the first value found among the parameter model's
default, the preset, the `--params` file and a `--param` flag, later ones
winning. The record keeps `preset: <name>` for information; what the preset
applied is written into the record itself, so the preset can be edited in a
later release without changing an experiment that used it. To run a variant
of a preset, create from it and edit the record before the first run, or
pass `--param` on top of it.

A preset's fabric is advice. The target is still yours, and the
methodology's own checks still decide whether it suits.

### Impairments for every run {#record-impairments}

An experiment can hold conditions that apply to every run it makes, beside
whatever the methodology does itself. The record's `impairments` list takes
the entries `fabricgym run --impairments` takes (see the
[Impairments guide](impairments.md)):

```yaml {caption="experiments/readme-demo/experiment.yaml"}
methodology: fabricgym.link_failure
experiment: readme-demo
target: link-failure-clos
preset: readme-demo
params:
  nbytes: 250M
  inject_fraction: 0.2
  cycles: 5
  locations: ['leaf1:eth2->spine2']
impairments:
  - name: cap-leaf1-eth1
    kind: clab-rate
    target: {node: leaf1, interface: eth1}
    params: {rate: 1gbit}
    trigger: {anchor: {kind: run_start}, tolerance: 1.0}
  # ... one per interface, eight in all
```

- Every entry's trigger must anchor on `run_start`. Each run applies the
  condition when it starts and lifts it when it ends, so a run's recorded
  impairments say what it was measured under.
- Core adds the list after the impairments a step already has, for a
  workload step and a callback-workload step alike.
- `create`, `check` and `validate` check each entry without touching
  hardware: it parses, its kind is installed, and its target and parameters
  suit the deployed fabric. An entry that repeats a name, or a kind and
  target, that a step declares is refused.
- `--impairments <file>` supplies the list from a file and replaces a
  preset's.
- Like the parameters, the list is frozen by the first `run`.

## Validate, then run

Four commands, each doing more than the last:

| Command | Does | Touches the fabric |
|---|---|---|
| [`experiment check`](../cli/experiment.md#experiment-check) | loads the record, checks its parameters, resolves the target to a deployed fabric and asks the methodology whether the fabric suits it | no |
| [`experiment create`](../cli/experiment.md#experiment-create) | writes the experiment record, then validates it as `validate` does | read-only |
| [`experiment validate`](../cli/experiment.md#experiment-validate) | loads the record, resolves the target to a deployed fabric, asks the methodology whether the fabric suits it, reads live facts off the target, then lists every step with the run that satisfies it, or `pending` | read-only |
| [`experiment run`](../cli/experiment.md#experiment-run) | validates, then runs the pending steps and the report | yes |

`create` has already validated what you wrote. Validate again whenever you
edit the record, or to see how far an experiment has got:

```bash
bin/fabricgym experiment validate clos-2026-10
```

```text
┏━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━┳━━━━━┳━━━━━━━━━┓
┃ step              ┃ slot              ┃ run ┃ state   ┃
┡━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━╇━━━━━╇━━━━━━━━━┩
│ leaf1-eth1-spine1 │ leaf1-eth1-spine1 │     │ pending │
│ leaf1-eth2-spine2 │ leaf1-eth2-spine2 │     │ pending │
│ leaf2-eth1-spine1 │ leaf2-eth1-spine1 │     │ pending │
│ leaf2-eth2-spine2 │ leaf2-eth2-spine2 │     │ pending │
└───────────────────┴───────────────────┴─────┴─────────┘
complete
results: /path/to/fabricgym/results
```

For the link-failure methodology, validation refuses a fabric that is not on
containerlab, has no leaf-spine link, or lacks a location you named.
`validate --json` prints the same steps for a machine, with the parameters'
JSON schema. `check` and `validate` also take `create`'s arguments with
`--dry-run` in place of a name: they check the experiment you describe and
write nothing, so you can preview one before creating it.

After the first run, `validate` still checks every step against the boards
as they read now. If a board's limits moved and a finished step's value is
no longer accepted, it prints a warning for that step; a pending step whose
value is no longer accepted is refused. `complete` means the plan will add no steps beyond these; a
search that decides its next step from earlier results says `more steps to
come`.

Then run it:

```bash
bin/fabricgym experiment run clos-2026-10
```

`run` prints which results store it uses, then a line per step:

```text
results: /path/to/fabricgym/results
== leaf1-eth1-spine1 10:02:11
   run 2026-10-14T10-02-14
== leaf1-eth2-spine2 10:14:40
   run 2026-10-14T10-14-43
...
```

Each step runs as a child process: a `fabricgym run` for a workload step,
or an internal `fabricgym experiment step` for a step that needs Python
around its trials, as link failure's do. A step passes when its child exits
0 and exactly one new finished run of this experiment appeared, and that run
reads back as the step's slot. A tag that came back wrong fails the step
that produced it, not a report weeks later.

Before the first step and after every step, the methodology's checks (if it
has any) verify the fabric is back where the experiment started. A failed
check stops the experiment even under `--on-failure continue`, because every
later run would be polluted.

`--on-failure` takes `stop` (the default), which ends the invocation at the
first failed step, or `continue`, which records the failure and moves on to
the next step.

Exit codes: `0` when the plan is complete and every step and check passed,
`1` when a step, a check or the report failed, `2` when the record, its
parameters, the target or the methodology's requirements refused it, or the
record was edited after the first run.
Ctrl-C (or SIGTERM) stops the running step cleanly and exits `130`.

### The experiment directory

Beside `experiment.yaml`, `experiments/<name>/` in the results tree holds the
experiment's own files, next to `runs/` and `reports/`:

| Path | Holds |
|---|---|
| `experiment.yaml` | the experiment record |
| `experiment.jsonl` | one JSON line per event: the planned slots, written again by every `create`, `validate` and pass of `run`, then `start` (the record's text and hash, the methodology id, the version, the results root), `facts`, `check`, `step`, `report`, `end` |
| `logs/<step>.log` | each step's output; a failed step's message points here |
| `steps/<step>.json` | a callback-workload step, as its child process reads it |
| `impairments/<step>.yaml` | the impairments a workload step held |
| `reports/` | the generated report, when the methodology names one |

The runs themselves go to the standard results tree, the one `run` writes
and viewers read.

## Resume

Run the same experiment again. Nothing reads `experiment.jsonl` to decide
what is done: the results store does. A step is done when a finished run in
the store carries this experiment's `experiment` tag, the methodology's
comparability key and the step's slot. So:

- an interrupted experiment continues where it stopped;
- a failed run leaves its step pending, and the next invocation retries it
  (a step that failed under `--on-failure continue` is not retried within
  the same invocation, so a broken step cannot loop);
- a run you started by hand counts if it carries the right tags.

The comparability key is what makes two runs the same experiment. For link
failure it is `nbytes`, `steady_per_cycle` and `inject_fraction`: change
`cycles` and the earlier runs still count; change `nbytes` and every step
is pending again.

> [!WARNING]
> Without `FABRICGYM_RESULTS_ROOT`, the store is the results root of the
> installation found from your working directory, as `run` finds it. Run one
> experiment from two directories that find different installations and the
> second finds neither its record nor any of the first's runs. `validate`
> and `run` print the results root they use as `results: ...`; set
> `FABRICGYM_RESULTS_ROOT` to pin it.

## How an experiment groups runs {#grouping}

Every run an experiment launches carries three kinds of tag:

::: defs
`experiment`
: The experiment's name: which experiment this run belongs to.

`fabricgym.methodology`
: The methodology's id.

the step's own tags
: Whatever the methodology stamps to identify the step. Link failure stamps
  `link_failure.location=<slug>`, plus `failure_location` with the
  readable label.
:::

An experiment is the group of runs with one methodology, one `experiment`
tag and one comparability key. Within it, each run fills a **slot**: the step
it satisfies. A slot is filled by its policy:

- **pick**: one run, the newest finished one by default. A rerun replaces a
  suspect run without deleting it. Link failure's slots, one per location,
  are pick slots.
- **combine**: every finished run, such as five deliberate baseline
  repeats. All of them reach the report, which decides how to aggregate
  them.

Live and incomplete runs are listed but never fill a slot. A second
occasion of the same methodology is a new experiment with a new name.

The tags make an experiment's runs easy to find from the command line too:

```bash
bin/fabricgym results query -t experiment=clos-2026-10
```

A run you start by hand joins an experiment when it carries the
`experiment` tag and the tags the methodology reads to place a run in a
slot. An experiment made only of hand-tagged runs has no record, so a
viewer cannot know which slots the plan expects: it can list only the slots
the runs fill.

## Reports over an experiment {#reports}

When the methodology names a report, `experiment run` generates it once the
plan is complete, over exactly the runs that satisfied the steps, into
`reports/` in the experiment directory. A report that fails exits `1`; the
runs stand, and you can generate it again yourself.

Link failure names the `fabricgym.link_failure` report. It has three
sections:

::: defs
Slowdown
: A table with a row per location: steady median job completion time, the failure
  iteration's median, their ratio, the worst stall and the fraction of
  failures with no impact. Beneath it, the median slowdown across
  locations, and a grouped bar chart of steady against cable cut.

Every round
: Job completion time for every iteration, one line per location. Failure
  iterations are not shaded.

Conditions
: The impairments each run held: the cut and every background condition,
  such as the rate caps.
:::

The report states a slowdown and passes no verdict: it has no criteria.

Any report can also be generated over an experiment's runs by tag:

```bash
bin/fabricgym results generate <report-id> -t experiment=clos-2026-10 -o reports/
```

The difference is the choice of runs. By tag, every run with that tag goes
in, reruns included. Through `experiment run`, each
slot's policy chooses: one run per pick slot, all runs of a combine slot.
See [`results generate`](../cli/results.md#results-generate) for the other
ways to select runs.

## Known limitations

- Steps run one at a time, and one invocation runs one experiment. Nothing
  stops two invocations against one fabric; don't.
- A methodology's facts are read again on every invocation, so a long
  resume pays for discovery each time.
- Closing the terminal kills the runner. The running step continues in its
  own session, and its run, if it finishes, is adopted on the next
  invocation.
- The link-failure comparability key does not include the target fabric, so
  give each fabric its own experiment name. `create` refuses a name that is
  already used, but runs you tag by hand under one name from two fabrics
  would mix.
