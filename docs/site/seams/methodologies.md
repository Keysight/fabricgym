# Methodologies Seam

A methodology is a named, parameterised procedure: the runs it takes, the
slots those runs fill, and the report that reads them. An operator applies
one to a deployed fabric by creating an **experiment** from it with
`fabricgym experiment create` and running it with `fabricgym experiment run`
([Experiments](../guides/experiments.md)). You publish one
[Methodology][fabricgym.methodologies.Methodology] value; core validates the
experiment's parameters against it, runs its steps, checks every new run,
resumes from the results store, generates its report, and groups the runs it
leaves behind into an experiment a viewer can show. This page builds a
small one: a sweep over the number of parallel iperf3 streams.

## What core calls, and when

Everything you write is a plain function over plain values. Core calls them
in this order, all in the launching process except the callback workloads:

| Field | Signature | Called |
|---|---|---|
| `params` | a pydantic model | when an experiment is created: its parameters are validated against it, and its JSON schema is the parameter form `validate --json` prints |
| `requires` | `(params, topology) -> list[str]` | by `create`, `validate` and `run`, against the deployed target, without touching hardware. Any string refuses the target |
| `discover` | `(params, target) -> facts` | by `create`, `validate` and `run`, once per invocation, to read live facts off the target. Optional: without it, facts are `None` |
| `resolve` | `(params, facts) -> params` | right after `discover`: returns the parameters with every relative sweep level, such as a percent of the board's range, replaced by its absolute value. The first `run` writes the result into the experiment record, so later invocations see absolute values. Leave an absolute value as it is. Optional: without it, the parameters are used as given |
| `validate` | `(params, facts) -> list[Problem]` | right after `resolve`: parameters this target cannot honour. Give a problem the `slot` id of the step it is about: once the levels are frozen, a problem about a slot that already has a finished run is a warning, and any other refuses |
| `checks` | [Check][fabricgym.methodologies.Check] values | `capture` once before the first step; `verify` before the first step and after every step |
| `plan` | `(params, facts, done) -> Next` | by `create` and `validate`, and on every pass of the `run` loop. The only source of steps. The slot ids it returns are recorded as the experiment's planned slots by `create`, `validate` and every pass of `run`, and a viewer uses the newest |
| `key`, `run_key` | `(params, target) -> str`, `(manifest) -> str \| None` | when scanning the store, on every new run, and by viewers: which runs are the same experiment |
| `slot` | `(manifest) -> Slot \| None` | the same: which step a run satisfies |
| `label` | `(manifest) -> str` | by viewers, for the subtitle under an experiment's name, called with its newest run's manifest |
| `report` | a report id | once the plan is complete: `fabricgym results generate` over the runs that satisfied the steps |
| `callback_workloads` | `{name: (ctx, args) -> None}` | in a step's child process, for a [CallbackWorkload][fabricgym.methodologies.CallbackWorkload] step |
| `presets` | [Preset][fabricgym.methodologies.Preset] values | when an experiment is created with `--preset`, and by `methodology list` |

**`plan` is pure.** Given the parameters, the facts and the finished runs
([Done][fabricgym.methodologies.Done]), it returns every
[Step][fabricgym.methodologies.Step] that should exist so far, satisfied or
not, inside a [Next][fabricgym.methodologies.Next]. Core matches each step
against the finished runs of its slot, oldest first, and runs only the
ones left over. A fixed sweep returns everything with `complete=True`; a
search reads its earlier results off `done`, returns one more step with
`complete=False`, and is called again after it runs.

**Every run is read back.** After a step's run finishes, core reads its
manifest through `run_key` and `slot` and fails the step unless they return
`key(params, target)` and the step's slot id. Write the readers to read what the
run recorded, not what you meant to stamp: `fabricgym run --tags` stores a
value that looks like a number as a float, so a tag stamped `"4"` comes back
as `4.0`.

## How runs become an experiment

Viewers read the same `run_key`, `slot` and `label` readers, so you
write a run's identity once. Each reader takes a run's manifest, so it sees
only what the run recorded. A viewer calls them for every run in the
results tree and never writes anything.

Core groups runs by the methodology that claims them, the run's `experiment`
tag and the comparability key `run_key` returns. The tag tells two
experiments of one methodology apart; the key stays in the group, so a name
reused by mistake on two fabrics still splits into two experiments. A run
that `run_key` maps to `None` is not part of any experiment of this
methodology.

Within an experiment, each slot's finished runs are its candidates, newest
first. A `pick` slot chooses the newest; a `combine` slot chooses all of
them. The viewer can override either in the experiment page's URL. The run
set the report gets is the chosen runs in slot order (`Slot.order`, then
id), then by start time. Core never merges runs: a combine slot hands every
run to the report, which decides how to aggregate them.

An experiment's start is its earliest run's start, and its status is
computed from its runs and plan. A reader that raises for one run leaves
that run out of the experiment, with a warning; the rest of the page renders.

## A minimal methodology

Each step runs the built-in `traffic` workload with a different
`--parallel`. The step's tags carry what the readers need; the
comparability key is the run duration, so a sweep at 10 s never adopts a
run at 30 s. Repeats of one stream count share a slot, and the slot's
`combine` policy hands all of them to the report.

```python {caption="acme_streams/methodology.py"}
from pydantic import BaseModel, Field

from fabricgym import methodologies, reporting


class Params(BaseModel):
    streams: list[int] = Field(description="parallel TCP streams, one slot each")
    duration: int = Field(10, ge=1, description="seconds per run")
    repeats: int = Field(1, ge=1, description="runs per stream count")


def _tag(manifest, name):
    """A numeric tag as an int: `--tags` stores 4 as 4.0."""
    value = (manifest.get("tags") or {}).get(name)
    return None if value is None else int(float(value))


def key(params, target):
    return f"duration={params.duration}"


def run_key(manifest):
    duration = _tag(manifest, "streams.duration")
    return None if duration is None else f"duration={duration}"


def slot(manifest):
    n = _tag(manifest, "streams.n")
    if n is None:
        return None
    return reporting.Slot(f"streams-{n}", f"{n} streams", "combine", (n,))


def label(manifest):
    return f"Stream sweep, {_tag(manifest, 'streams.duration')} s runs"


def plan(params, facts, done):
    steps = []
    for n in params.streams:
        tags = {"streams.n": str(n), "streams.duration": str(params.duration)}
        for r in range(1, params.repeats + 1):
            steps.append(
                methodologies.Step(
                    name=f"streams-{n}-r{r}",
                    slot=slot({"tags": tags}),
                    tags=tags,
                    run=methodologies.RegisteredWorkload(
                        "traffic", ("--parallel", str(n), "--duration", str(params.duration))
                    ),
                )
            )
    return methodologies.Next(tuple(steps), complete=True)


METHODOLOGY = methodologies.Methodology(
    id="acme.streams",
    title="Stream sweep",
    params=Params,
    key=key,
    run_key=run_key,
    slot=slot,
    label=label,
    plan=plan,
)
```

An operator creates an experiment from it:

```bash
bin/fabricgym experiment create acme.streams --name streams-2026-10 \
    --target my-fabric --param streams=[1,2,4,8] --param repeats=3
```

`create` writes the experiment record and validates it. The record names the
methodology, the experiment, the target and the resolved parameters:

```yaml {caption="experiments/streams-2026-10/experiment.yaml"}
methodology: acme.streams
experiment: streams-2026-10
target: my-fabric
params: {streams: [1, 2, 4, 8], duration: 10, repeats: 3}
```

A [RegisteredWorkload][fabricgym.methodologies.RegisteredWorkload] step becomes a child
`fabricgym run <workload> --topology <target> --tags <tags> <run_args>
<args>`; core adds the `experiment` and `fabricgym.methodology` tags itself,
and a step may not set either. For a step that needs Python around its
trials (a fault fired from inside one iteration, say), return a
[CallbackWorkload][fabricgym.methodologies.CallbackWorkload] naming one in
`callback_workloads` instead. The callback workload runs in the child with a
[StepContext][fabricgym.methodologies.StepContext] and must call
`ctx.run_trials(...)` exactly once. The run collects telemetry as
`fabricgym run` does: the child builds its own telemetry manager, and the run
labels the gNMI collector with its in-progress marker, so another
installation can reclaim the collector of a step that was killed. The context
carries the configuration and manager that `run_trials` forwards. Its `args` must be JSON values, because
the step crosses a process boundary.

### Checks, discovery and requirements

The example needs none of them. Add them when the target can drift or
refuse:

- `requires` reads the deployed topology: "needs at least two hosts",
  "needs a containerlab fabric".
- `discover` reads live facts through
  [Target][fabricgym.methodologies.Target]`.run_on(node, command)`, which
  uses the node's own executor and the site's credentials; `resolve` turns
  relative levels into values from those facts, and `validate` then
  refuses parameters the facts rule out ("150 W is below this board's
  200 W floor").
- A [Check][fabricgym.methodologies.Check] captures a reference before the
  first step and verifies against it after every step. Mark a
  [Problem][fabricgym.methodologies.Problem] `transient` when it may clear
  on its own, and give the check a
  [Settle][fabricgym.methodologies.Settle] to retry it.

### Presets

A [Preset][fabricgym.methodologies.Preset] is a named starting point for an
experiment: parameter values and, optionally, impairments for every run. It
ships with the methodology, so it versions with the code that reads it.

```python {.illustrative caption="acme_streams/methodology.py"}
from fabricgym.methodologies import Preset

QUICK = Preset(
    name="quick",
    title="Four streams, short runs",
    description="One slot at four streams, three 5 s repeats.",
    params={"streams": [4], "duration": 5, "repeats": 3},
)

METHODOLOGY = methodologies.Methodology(..., presets=(QUICK,))
```

| Field | Holds |
|---|---|
| `name` | Unique in the methodology; letters, digits, `-` and `_`. What `--preset` takes |
| `title`, `description` | What `methodology list` and a viewer show |
| `params` | Values laid over the parameter model's defaults, key by key. A `--params` file and `--param` flags still override them |
| `impairments` | Entries applied to every run of the experiment, in the shape `fabricgym run --impairments` takes. Each trigger must anchor on `run_start` |
| `fabric` | A shipped fabric spec the preset was written for, such as `examples/link-failure-clos.yaml`. Advice: the target is the operator's choice, and `requires` still decides whether it suits |

`fabricgym experiment create acme.streams --preset quick --name q1 --target <fabric>`
starts the record from it. The record keeps `preset: quick` for
information, and holds everything the preset applied. `fabricgym methodology list`
prints each preset under its methodology.

### A report

Set `report=` to a report id. Core generates that report when the plan is
complete. Without a report there is nothing to generate: the experiment
still has its slots and the runs that fill them.

## Register it

```toml {caption="pyproject.toml"}
[project.entry-points."fabricgym.methodologies"]
streams = "acme_streams.methodology:METHODOLOGY"
```

The value is a `Methodology`, or a list of them. Once the package is
installed, `fabricgym methodology list` shows it. An id must be unique among
installed methodologies, and it is what `experiment create` names.

## Test it

The plan and the readers are pure, so they test without a fabric. The test
that matters is the read-back: build the runs the steps would produce, with
their tags stored the way `fabricgym run --tags` stores them, and check that
every one reads back as its step. A
[finished_run][fabricgym.testing.finished_run] from `fabricgym.testing`
writes a committed run directory with those tags.

```python
import json
from pathlib import Path

from fabricgym import methodologies, testing


def stored(tags):
    """Tags as `fabricgym run --tags` records them: numbers as floats."""
    out = {}
    for k, v in tags.items():
        try:
            out[k] = float(v)
        except ValueError:
            out[k] = v
    return out


def test_every_step_reads_back(tmp_path):
    params = Params(streams=[1, 4], duration=30, repeats=2)
    nxt = METHODOLOGY.plan(params, None, methodologies.Done({}))
    assert [s.name for s in nxt.steps] == [
        "streams-1-r1", "streams-1-r2", "streams-4-r1", "streams-4-r2",
    ]
    assert nxt.complete
    for i, step in enumerate(nxt.steps):
        tags = {"workload": "traffic", "experiment": "e1", **stored(step.tags)}
        run = testing.finished_run(tmp_path, f"run-{i}", tags=tags)
        manifest = json.loads((run / "manifest.json").read_text())
        assert METHODOLOGY.run_key(manifest) == METHODOLOGY.key(params, None)  # this key ignores the target
        assert METHODOLOGY.slot(manifest).id == step.slot.id


def test_other_runs_are_not_ours():
    assert METHODOLOGY.run_key({"tags": {"workload": "traffic"}}) is None
    assert METHODOLOGY.slot({"tags": {}}) is None


def test_steps_survive_the_process_boundary():
    steps = METHODOLOGY.plan(Params(streams=[2]), None, methodologies.Done({})).steps
    for step in steps:
        data = json.loads(json.dumps(methodologies.step_to_dict(step)))
        assert methodologies.step_from_dict(data) == step


Path("t").mkdir()
test_every_step_reads_back(Path("t"))
test_other_runs_are_not_ours()
test_steps_survive_the_process_boundary()
```

A search's plan is worth testing the same way with a non-empty
[Done][fabricgym.methodologies.Done]: build
[DoneRun][fabricgym.methodologies.DoneRun] values for the runs so far and
assert on the next step it returns.

To see the experiment end to end, install the package into a checkout, create
an experiment and run it, then look at its runs with
`fabricgym results query -t experiment=<name>`.

## Read experiments back

A tool that shows experiments, or a test of your readers against a whole
results tree, calls
[group_experiments][fabricgym.methodologies.group_experiments]. It takes a
registry of methodologies, the run entries of a results tree and the
results root, and returns one
[Experiment][fabricgym.methodologies.Experiment] per experiment tag,
methodology and comparability key, newest first. Nothing is stored: every
call reads the runs' manifests and the experiment records again.

The example continues from the test above. It writes the runs a
two-step plan would produce under a results root, with the `experiment`
and `fabricgym.methodology` tags core stamps on a launched run, then lists
them with [open_query_service][fabricgym.runs.open_query_service] and
groups them:

```python
from fabricgym import runs

registry = methodologies.MethodologyRegistry()
registry.register(METHODOLOGY)

root = Path("results")
params = Params(streams=[1, 4], duration=30)
steps = METHODOLOGY.plan(params, None, methodologies.Done({})).steps
for i, step in enumerate(steps):
    tags = {
        "workload": "traffic",
        "experiment": "streams-2026-10",
        "fabricgym.methodology": METHODOLOGY.id,
        **stored(step.tags),
    }
    testing.finished_run(
        runs.runs_dir(root),
        f"2026-10-01T10-0{i}-00",
        tags=tags,
        start=f"2026-10-01T10:0{i}:00+00:00",
        end=f"2026-10-01T10:0{i}:30+00:00",
    )

service = runs.open_query_service(root)
try:
    entries = service.entries()
finally:
    service.close()

(experiment,) = methodologies.group_experiments(registry, entries, root)
assert experiment.name == "streams-2026-10"
assert experiment.identity == "duration=30"
assert [filled.slot.id for filled in experiment.slots] == ["streams-1", "streams-4"]
assert experiment.slots[1].default() == ["2026-10-01T10-01-00"]
assert experiment.status == "complete"
assert not experiment.has_record and experiment.setup is None
```

- **Runs need both tags.** A run without an `experiment` tag belongs to
  no experiment, and one whose `fabricgym.methodology` tag names another
  methodology is not read by yours.
- **Any objects with `run_id`, `manifest` and `state` work** as the run
  entries; [RunEntry][fabricgym.runs.RunEntry] is the one core lists. A
  run without a manifest is ignored, and only `finished` runs fill a slot.
- **Records attach plans.** With an experiment record under the root,
  the record's newest `plan` event marks unfilled slots and decides
  `partial` against `complete`. A record no run matches is an experiment
  of status `created`. [write_experiment_record][fabricgym.testing.write_experiment_record]
  writes one for a test, with an optional plan event.
- **Records carry the setup.** An experiment with a record has
  [`setup`][fabricgym.methodologies.ExperimentSetup]: the target, the preset it
  came from, its parameters, the impairments every run applies and the extra run
  arguments, as the record holds them, for a viewer to show. Without a record
  it is `None`.
- **A methodology that is not installed** still groups, by the two tags
  alone, with no slots.

## Run steps from your own process {#embed}

A test harness that drives the steps itself, one test case per step for
instance, and holds a deployed topology rather than a fabric label uses
[Embedded][fabricgym.methodologies.Embedded]. It writes the experiment record
`experiment create` would and runs the same code as `experiment run` for
each part, so its runs group and report as the CLI's:

```python {.illustrative caption="tests/test_failover.py"}
from pathlib import Path

from fabricgym import methodologies
from fabricgym.telemetry import TelemetryConfig

experiment = methodologies.Embedded(
    methodologies.load_methodology("acme.failover"),
    {"locations": ["leaf-spine"]},
    topology,  # a DeployedTopology the harness built
    experiment="failover-2026-12",
    results_root=Path("results"),
    target="clos@lab",  # the fabric's label, if the harness has one
    # The harness's telemetry, if any: both or neither.
    telemetry=TelemetryConfig(enabled=True),
    telemetry_manager=manager,  # an open TelemetrySession, for example
)
experiment.prepare()  # raises methodologies.Refused with the problems
experiment.capture_checks()
for step in experiment.steps():
    experiment.run_step(step.name)  # raises methodologies.StepFailed
    assert experiment.verify_checks() == []
experiment.report(Path("report"))
```

- **Callback-workload steps only.** Each step runs in the harness's process
  through the methodology's callback workload; a plan holding a
  [RegisteredWorkload][fabricgym.methodologies.RegisteredWorkload] step is
  refused, since that step needs a fabric label for `fabricgym run`.
- **A rerun resumes.** An existing record with the same parameters is
  reused, and `steps()` leaves out the steps finished runs already satisfy.
- **`prepare()` starts the experiment** as `experiment run` does: before the
  first run it freezes the resolved parameters into the record, which the
  callback workloads then receive, and the record is locked from then on.
- **The CLI resumes it only with a label.** The record's target is `target`,
  or the topology's name without it. The `fabricgym experiment` commands
  can validate, run or resume the experiment only when that target resolves
  as a fabric label; `fabricgym results generate` reads its runs either way.

## See also

- [Experiments](../guides/experiments.md): creating, validating and running
  an experiment, from the operator's side.
- [Reports Seam](reports.md): the report a methodology names.
- [`fabricgym experiment`](../cli/experiment.md) and
  [`fabricgym methodology`](../cli/methodology.md) in the CLI reference.
