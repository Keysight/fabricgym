---
nav-order: 10
---
# Methodologies

A methodology is a procedure of runs over a target fabric, published by
an installed package as one Python value. It is planned from typed
parameters and the facts discovered on the target, checked before and
after every run, resumed from the results store, and reported on as one
run set. This page is the shape of that value and why; writing one is in
the [Methodologies Seam](../../seams/methodologies.md), and the runner
that drives it in [Experiments](experiments.md).

## Purpose {#purpose}

A procedure with a driver of its own cannot be listed, checked against a
fabric, previewed or run by anything but its own command line, and every
new procedure means another driver. Core therefore has one runner, and a
plugin publishes one value: the
[Methodology][fabricgym.methodologies.Methodology].

- It is published through the `fabricgym.methodologies` entry-point
  group. The vocabulary is public as `fabricgym.methodologies`; the code
  is in `fabricgym/_methodologies/`.
- The running example here is the built-in `fabricgym.link_failure`,
  which fails each leaf-spine link during a live collective
  ([The Link-Failure Methodology](link-failure.md)).

Out of scope, by design:

- **Structure inside a run:** phases, concurrent workloads,
  steady-state gates, wall-clock events. A step is one run of today's
  kinds. [What the model must still represent](#paper) says where that
  attaches.
- **Concurrency between runs.** Steps run one at a time.

## Shape {#shape}

```mermaid
flowchart LR
    ER["experiment record<br/>methodology, name, target, params"] --> L[fabricgym experiment run]
    EP["fabricgym.methodologies<br/>entry point"] --> E[Methodology value]
    E --> L
    L --> S1["static: params, requires(topology)"]
    S1 --> S2["live: discover, resolve, validate,<br/>capture references"]
    S2 --> P["plan(params, facts, done) → Next"]
    P --> X["each pending step:<br/>child process → one run"]
    X --> V["read the run back, run the checks,<br/>append to the event log"]
    V --> P
    P -- "no pending steps, complete" --> R["report over the run set"]
    RS[(results store)] --> P
    X --> RS
```

**The plan function is the only source of steps, and it is pure.** Given
the parameters, the discovered facts and the runs already finished, it
returns the steps that should exist. Resume, the validation preview,
expected slots and a closed-loop search are all consequences of calling
it again.

## The value {#values}

`Methodology` is a frozen dataclass, generic in `P` (its parameter
model) and `F` (the type `discover` returns).

| Field | Signature | Default | Asked for |
|---|---|---|---|
| `id` | `str` | required | The record's `methodology`, and the `fabricgym.methodology` tag on every run |
| `title` | `str` | required | Listings |
| `params` | `type[P]`, a pydantic model | required | Validating the record's `params`; its JSON schema is the parameter form |
| `key` | `(params, target) -> str` | required | The comparability key an experiment's runs must have |
| `run_key` | `(manifest) -> str \| None` | required | The same key read off a run; `None` means "not ours" |
| `slot` | `(manifest) -> Slot \| None` | required | Which slot a run fills |
| `label` | `(manifest) -> str` | required | An experiment's subtitle, from any member run |
| `plan` | `(params, facts, done) -> Next` | required | Every step that should exist so far |
| `report` | `str \| None` | `None` | The report generated over the consumed runs |
| `requires` | `(params, topology) -> list[str]` | `no_requirements` | Static refusal: no device contact |
| `discover` | `(params, target) -> F` | `None` | Live facts; absent, facts are `None` |
| `resolve` | `(params, facts) -> P` | `as_given` | Relative sweep levels to absolute values |
| `validate` | `(params, facts) -> list[Problem]` | `no_problems` | Parameters the discovered target cannot honour |
| `checks` | `tuple[Check, ...]` | `()` | Verified before the first step and after each |
| `callback_workloads` | `Mapping[str, (ctx, args) -> None]` | `{}` | The callback workloads `CallbackWorkload` steps name |
| `presets` | `tuple[Preset, ...]` | `()` | Named starting points for an experiment |

Every callable runs in the launching process, except the callback workloads (`callback_workloads`), which run in a step's child process.

What a plan is made of:

| Value | Holds | Constraint |
|---|---|---|
| [Step][fabricgym.methodologies.Step] | `name`, `slot`, `tags`, `run`, `impairments` | `name` is unique in the plan and uses letters, digits, `_`, `.`, `-`: it names log and spec files. A tag key may not be one core stamps. |
| [RegisteredWorkload][fabricgym.methodologies.RegisteredWorkload] | `workload`, `args` | `args` may not hold `--tags` |
| [CallbackWorkload][fabricgym.methodologies.CallbackWorkload] | `name`, `args` | `args` are JSON values only: the step crosses a process boundary |
| [Next][fabricgym.methodologies.Next] | `steps`, `complete` | No two steps share a name. `complete=True` means no step will ever be added. |
| [Done][fabricgym.methodologies.Done] | The finished runs by slot id, oldest first | Built by core, read by `plan` |
| [Problem][fabricgym.methodologies.Problem] | `text`, `transient`, `slot` | `slot` is set by `validate` to tie a problem to a step |
| [Check][fabricgym.methodologies.Check] | `name`, `capture`, `verify`, `settle` | A `verify` that raises is one non-transient problem |
| [Preset][fabricgym.methodologies.Preset] | `name`, `title`, `description`, `params`, `impairments`, `fabric` | `name` is unique in the methodology and uses letters, digits, `-`, `_`. `fabric` is advice. |

The link-failure plan is the whole idea in a dozen lines:

```python {.illustrative caption="fabricgym/_methodologies/link_failure/definition.py"}
def plan(params: LinkFailureParams, facts: list[Location], done: Any) -> Next:
    return Next(
        tuple(
            Step(
                loc.slug,
                _slot(loc),
                {LOCATION_TAG: loc.slug},
                CallbackWorkload("location", {"location": loc.label}),
            )
            for loc in facts
        ),
        complete=True,
    )
```

### Target and step context {#target}

[Target][fabricgym.methodologies.Target] is what discovery and checks
see: the record's `target` label, the deployed topology it resolves to,
the experiment's directory, and `run_on(node, command, timeout=60)`.

- `run_on` runs a command on a topology node through the node's own
  executor and the site's credentials. A failure raises `TargetError`
  naming the node and the command.
- **Nothing in an experiment says how to reach a host.** That belongs to
  the site. The hosts a methodology acts on are nodes of the deployed
  topology, so the target supplies them too.
- `plugin_settings(name, model)` returns the site's `plugins.<name>`
  block validated by the plugin's own model, with relative paths
  resolved against the site file's directory.

[StepContext][fabricgym.methodologies.StepContext] is what a callback workload
gets in the child process: the `Target`, the validated params, the
`Step`, the full tags, the parsed impairment specs, and `run_trials`.

- `run_trials(trial, *, name, repetitions, **kwargs)` is
  `fabricgym.trials.run` with the topology, the standard results
  repository, the tags, the impairments, the lab directory and the
  credential store filled in.
- A callback workload calls it **exactly once**: a step is one run. A second call
  raises, and one that returns without calling it fails the step.
- Tags passed by the callback workload are merged *under* the step's, which win, so
  read-back cannot be defeated. Impairments passed by the callback workload replace
  the step's.
- **Facts are not passed to a callback workload.** They are an arbitrary type
  and do not cross the process boundary. A callback workload derives what it needs
  from its `args` and the topology.

### Two keys, read back {#keys}

Two declarations decide which runs belong where, and each is written
once.

- **The comparability key** says which runs are the same experiment.
  `key(params, target)` is what an experiment's runs must have;
  `run_key(manifest)` reads it off a run. Incidental inputs stay out of
  it. Link failure's key is `nbytes`, `steady_per_cycle` and
  `inject_fraction`; `cycles` and the timeouts are left out, so a run
  with more cycles still counts.
- **The slot** says which step a run satisfies. `Step.slot` is what the
  plan wants; `slot(manifest)` reads it off a run. Several steps with
  one slot id are repeats.

**Every run is read back.** After a step's run finishes, core reads the
new manifest through `run_key` and `slot`, and fails the step unless
they return the experiment's key and the step's slot id:

```python {.illustrative caption="fabricgym/_methodologies/done.py, read_back"}
if run_key != key:
    return f"it reads back with key {run_key!r}, not the experiment's {key!r}"
if slot is None or slot.id != step.slot.id:
    return f"it reads back as slot {slot.id if slot else None!r}, not {step.slot.id!r}"
return None
```

- A tag typo, a type lost in a tag (`900` back as `900.0`), or a reader
  that disagrees with the planner fails the first run that shows it, not
  a report weeks later.
- The readers stay the plugin's, because they must also read runs made
  before the methodology existed, if those should count.

### Done and matching {#done}

`Done` holds the finished runs of this experiment: state `finished`,
both tags this experiment's, `run_key` equal to the key, and a slot that
is not `None`. Each step of the plan consumes the oldest unconsumed run
of its slot id; a step with nothing left to consume is pending. Resume
needs no state file. The rules and the code are under
[Done and resume](experiments.md#done).

### Sweep levels {#levels}

A sweep written in one lab's own values does not travel. A GPU power
sweep that goes down to 150 W fails mid-experiment on boards that accept
200 to 400 W, after the earlier steps have used their time. A
methodology therefore declares a sweep's levels in terms that fit any
target, and its `resolve(params, facts)` turns them into concrete values
from the discovered facts. `plan` and `validate` receive the result, so
a frozen experiment and a fresh one look the same to them.

Levels may be **percentages**, or a **maximum, minimum and step size**.
Explicit absolute values stay allowed; `validate` refuses one the target
cannot take. The rules:

1. **A percentage is of the range,** minimum to maximum. 0% is the
   target's floor and 100% its ceiling, so every percentage is valid on
   every target. A percentage of the maximum can fall below the floor,
   which is the failure this removes.
2. **A step size is the largest spacing allowed.** The sweep includes
   both endpoints and spaces its steps evenly; there is no short last
   step.
3. **Discrete values snap to the nearest supported one.** A tie goes to
   the lower.
4. **Slot ids are positions,** counted from the mildest step, with the
   resolved value as the label (`step-2`, labelled "280 W"). A slot then
   means the same thing on every target.
5. **Resolved levels freeze at the experiment's first `run`.** That run
   writes `resolve`'s output to the
   [record](experiments.md#record)'s `params` and keeps the original
   under `requested`. Until then, `validate` resolves again each time.
6. **After the freeze `resolve` sees only absolute values,** so it must
   leave an absolute value as it is.
7. **A frozen experiment is re-validated in full.** `validate` ties each
   problem to its step's slot id. Core prints a problem about a slot
   that already has a finished run as a warning and refuses on any
   other, so a limit that moved fails only the steps still to run.

The shared helpers, in `fabricgym/_methodologies/levels.py`:

| Helper | Returns |
|---|---|
| `percent_of_range(percents, minimum, maximum)` | `minimum + p / 100 * (maximum - minimum)` for each; a percent outside 0 to 100 raises |
| `stepped(minimum, maximum, step)` | The smallest `n` with `(maximum - minimum) / n <= step`, then `n + 1` evenly spaced values, unrounded |
| `nearest_supported(value, supported)` | The member of `supported` closest to `value` by absolute distance |

**Impairments stay strict.** An impairment sets exactly the value it is
given and fails when the target cannot take it. Fitting happens in the
methodology's `resolve`, never in the impairment:

- The step's concrete value is needed early: for its slot id, for the
  tags `slot()` reads back, and for the preview.
- Snapping silently at apply time would hide that the requested and
  applied values differ.
- Impairments are generic. A power-cap impairment should not know what a
  methodology means by "level 3 of 6".

**Comparability is a per-sweep decision.** "60% of the range" is
different watts on different boards. A report should name the resolved
values beside the positions.

### What an experiment reads {#grouping}

A methodology publishes no grouping value of its own.
[Grouping](experiments.md#grouping) fills an experiment's slots from
four fields: `run_key` (which runs belong), `slot` (which slot a run
fills, and its policy), `label` and `report`. That is why a plugin
writes its run identity once.

## Inputs {#inputs}

There is no hand-written file ahead of time. `experiment create` takes
the inputs, validates them, and writes the record.

| Input | Where it comes from |
|---|---|
| Methodology, experiment name, target | Arguments to `create`, kept in the record |
| The hosts, the hardware, anything that is lab wiring | The target: the deployed topology, and the site's `plugins:` block |
| The workload | The methodology: fixed, or a parameter, as its author chooses |
| Which steps run, and their sweep levels | The methodology's defaults, with levels written relatively |
| An override of a default | `--param key=value` with a dotted key, or `--params FILE` holding only the methodology's parameters; the flag wins |
| Extra arguments for every workload step | `--run-arg` on `create`, kept in the record because it changes what runs |
| What to do when a step fails | `--on-failure` on `run` |

### The site-files contract {#site-files}

A site's `plugins.<name>` block often names other files: a plugin's
configuration, which may name more. Core runs the block and never lists
those files. A tool that shows or edits a site does, so the plugin says
which files they are.

**Seam:** the site file's absolute path and the parsed block in, a
format-1 reply out. The entry-point group is `fabricgym.site_files`
(`SITE_FILES_GROUP`), the reply matches `SITE_FILES_SCHEMA`, and
`site_files_problem` checks it. All three are in
`fabricgym/_methodologies/site_files.py` and public from
`fabricgym.methodologies`.

- The entry point is **named for the block's key**. Its value is a
  callable `(site_path: str, block: dict) -> dict`.

```toml {caption="pyproject.toml"}
[project.entry-points."fabricgym.site_files"]
acme = "acme_pairs.site:site_files"
```

```json {caption="a reply for the acme block"}
{
  "format": 1,
  "files": [
    {"path": "/labs/lab-a/fabric/sites/acme.yaml", "kind": "acme-config",
     "label": "acme config", "origin": "authored", "schema": null}
  ],
  "block_schema": {"type": "object"}
}
```

- Every key shown is required. Keys the schema does not name are
  allowed and ignored.
- `files` holds at most 100 entries.
- `path` is absolute, and listed whether or not the file exists.
- `kind` is `<name>-<id>` with a non-empty id.
- `origin` is `authored` or `generated`.
- `schema` (per file) and `block_schema` (for the block) are JSON
  Schemas or `null`.

`site_files_problem(reply, name)` returns the first problem or `None`.
It checks the schema, then what a schema cannot say:

```python {.illustrative caption="fabricgym/_methodologies/site_files.py"}
prefix = f"{name}-"
for item in reply["files"]:
    if not Path(item["path"]).is_absolute():
        return f"path {item['path']!r} is not absolute"
    try:
        os.path.realpath(item["path"])
    except (OSError, ValueError) as exc:
        return f"path {item['path']!r} cannot be resolved ({exc})"
    if not item["kind"].startswith(prefix) or len(item["kind"]) == len(prefix):
        return f"kind {item['kind']!r} is not {prefix}<id>"
```

and that every schema is itself a valid JSON Schema.

- The callable imports nothing from its caller and **never raises for
  user input**: an invalid block still lists what it can.
- **Core defines the contract and does not call it.** Bounding a slow
  callable, and deciding what a listed file outside the lab means, is
  the caller's business.

## What the runner asks of a methodology {#running}

Seen from a methodology, one `experiment run` calls, in order:

1. **Static:** `params` validation, then `requires(params, topology)`.
2. **Live:** `discover`, `resolve`, `key`, `validate`, then each check's
   `capture`. The reference is the target's starting state, not a
   vendor default.
3. **Loop:** `plan` with the current `Done`, on every pass. No pending
   step with `complete=False` is a broken plan and fails the run.
4. **Around each step:** every check's `verify`, retried under `Settle`
   while every problem is transient; after it, `run_key` and `slot` on
   the new run.
5. **At the end:** `report`, generated over exactly the consumed runs.

Whatever one of these raises is a refusal naming it, not a traceback.
The full sequence, the failure policies and the child-process details
are under [Running](experiments.md#running).

## Link failure as an instance {#link-failure}

| Field | `fabricgym.link_failure` |
|---|---|
| `params` | `LinkFailureParams`: the sweep's parameters plus `locations: list[str] = []` (empty: every leaf-spine link) |
| `key` / `run_key` | `nbytes`, `steady_per_cycle`, `inject_fraction` / the same from the run's recorded workload parameters. A run without the location tag reads as `None`. |
| `slot` | One `pick` slot per failure location, ordered by leaf then interface. The id is the location's slug; the step tag is `link_failure.location=<slug>`. |
| `requires` | A containerlab fabric with at least one leaf-spine link; named locations must exist |
| `discover` | The locations to fail: `list[Location]` is its `F` |
| `plan` | One `CallbackWorkload("location", {"location": label})` per location; `complete=True` |
| `callback_workloads["location"]` | Runs the location through `ctx.run_trials`, with its ring servers and convergence wait around it |
| `report` | None |

It is registered like any plugin's:

```toml {caption="pyproject.toml"}
[project.entry-points."fabricgym.methodologies"]
link_failure = "fabricgym._methodologies.link_failure.definition:METHODOLOGY"
```

## What the model must still represent {#paper}

Four procedures were written out against the shape without being built,
to test it. Each note says what fits today and what it would add.

**Multi-tenant interference.** Per overlap level: two isolated steps and
one contended step, paired by slot id (`iso-1-<level>`,
`contended-<level>`); the report computes the overlap from the isolated
runs. Fits as it is at the experiment level. Missing: a run with two
workloads on one clock. That is a third `run` kind, and the `Step.run`
union is where it attaches.

**Mixed inference.** The same shape: isolated per class, then contended
in both orders. Missing, inside the contended run: a steady-state gate
between actors, and the workload itself.

**SLO-bounded goodput search.** The case the shape was built for. The
outer axis and the inner search both live in `plan`: it reads the
finished trials from `Done` (`DoneRun.path` and its manifest give each
trial's result), bisects between the last pass and the first fail, and
returns one more step per call with `complete=False` until every
bracket is under tolerance. Each trial is its own slot, so a rate
already run is never rerun and a resumed search continues where it
stopped. Nothing in the model changes for it.

**24-hour soak.** One step, so the experiment level is trivial. Missing,
inside the run: a fault scheduled hours in, and checkpointing across a
component restart. A soak repeated weekly is the same methodology with a
new experiment name.

**What they confirmed:** the structure above a run (axes, repeats,
pairing, closed loops, occasions) fits `plan`, slots and `Done` in all
four. Every gap is inside one run.

## Invariants {#invariants}

- `plan` is pure and is the only source of steps.
- A step is one run, in one child process.
- A step crosses the process boundary as JSON; nothing is pickled and
  the child never plans.
- Every new run is read back through `run_key` and `slot`.
- Fitting a level to a target happens in `resolve`, before `plan`.
- After the first `run`, `resolve` is given only absolute values.

## Decisions {#decisions}

| Decision | Why | Rejected | Reversal |
|---|---|---|---|
| A pure `plan(params, facts, done) -> Next` is the only source of steps | One function gives the preview, expected slots, resume and closed loops; it unit-tests without hardware | A fixed axes × repeats matrix (cannot express a search); an imperative driver (cannot be previewed) | A matrix helper that builds a `plan` can be added on top |
| A Python value, not a declarative file | Planning, reading runs back and checks are code | Declarative YAML; an imperative driver function | None |
| Every step runs in a child process | A crash or hang cannot take the record with it; a log per step; cancel is a signal; a supervisor watches one process tree | In-process steps | Run callback-workload steps in-process if child start-up cost ever matters |
| Steps are serialisable; a callback-workload step names a callback workload plus JSON args | The child must rebuild the step without planning again | Pickling callables; planning in the child | None |
| Every run is read back through `run_key` and `slot` | Catches tag typos and reader/planner disagreement at the first run | A core-owned typed identity schema: it could not read runs made before the methodology, which the plugin's reader must anyway | A schema helper that generates `slot` and the tags from one model |
| `requires` is a callable over the deployed topology | A field inventory for a declarative mapping was never designed, and real methodologies need checks three keys cannot say | A declarative `qos` / `mtu` / `routing` mapping | Provide the mapping as a helper that returns a `requires` callable |
| An experiment name is required | An unnamed launch adopts every earlier occasion's runs | An optional name | None |
| No results path in the record | One tree, the one every other command reads | A per-experiment results path | Add the field |
| The link-failure key omits the target label | The experiment's name separates occasions | Keeping the label in the key | Cost if wrong: two fabrics sharing one experiment name mix their runs. `key` receives the target, so the label can be added. |
| `key` receives the target as well as the parameters | A hardware identity comes from the target | A key over parameters alone | Put the identity back into `params` |
| A failed check stops even under `continue` | A dirty target pollutes every later run | Honouring `continue` | A per-check policy |
| Facts are not passed to callback workloads | Arbitrary types do not cross the process boundary | Serialising facts | Require facts to be JSON and pass them |
| A methodology with no report is still listed, without a report | `report` is optional | Pointing it at a generic report | None needed: name a report when one exists, as link failure does |
| A methodology publishes `presets`, named starting points: parameters, record impairments and a shipped fabric | The preset ships with the code that interprets it and versions with it, a test can create every preset against a fixture topology, and a viewer reads it from the registry. Plugins publish presets the same way. | Example record files, which a viewer must find and nothing keeps in step with the parameter model | Add example record files beside the presets; nothing about presets stops that |
| A preset's `fabric` is advice | The target is the operator's; `requires` already decides whether it suits | Making the fabric a requirement, or deploying it | Have `create` refuse a target that is not the preset's fabric |
| The published procedure is a `Methodology` | "Experiment" is the named instance; the procedure needed its own noun | `Method`, too common a word in Python to search for; `Experiment` for the procedure | Rename the class, subject and group |
| Sweep levels are percentages or maximum, minimum and step, resolved from facts | Lab-specific values do not travel between targets | Operator-written absolute values only | Absolute values stay allowed, so a methodology can opt out |
| A percentage is of the range | Every percentage is valid on every target | A percentage of the maximum, which can fall below the floor | Change the helper, and the methodology's wording |
| A step size is the largest spacing; endpoints included, steps even | No short last step | Stepping down from the maximum and appending the minimum | Change the helper |
| Discrete values snap to the nearest supported one, through a shared helper | Each methodology should not reimplement the fitting | Per-methodology fitting | Drop the helper |
| Slot ids are positions, labelled with the resolved value | A slot means the same on every target | Slot ids as the resolved value | Id by value; reports then differ across targets |
| Fitting happens before `plan`; impairments stay strict | The concrete value is needed for slot ids, the read-back and the preview; no silent snapping | Fitting in the impairment | Add a relative-level form to an impairment spec |
| `resolve` is its own field, and the first `run` stores its output | Freezing needs a value that can be stored. `plan` has no input for frozen levels, facts cannot be stored, and a search has no fixed step list to store. | Resolving inside `plan`; storing the facts; storing the steps | Fold `resolve` into `plan` and store resolved levels in a key `plan` reads |
| `validate` returns `Problem`s that may name a slot | Core can tell a warning about a finished step from a refusal only if it knows which step a problem is about | Plain strings, every one refused | Return strings and refuse on any problem |
| The workload comes from the methodology; hosts and hardware from the target | Operator-owned inputs mixed methodology and topology concerns | Keeping them as parameters | Move a field back into `params` |
| A site carries per-plugin settings in `plugins:`, read through `Target.plugin_settings` | The target already carries the site's lab wiring, and the plugin's own model validates its block | A methodology parameter; a core-owned config schema | Move the block into a parameter |
| Paths in parameters are stored absolute in the record | With no file there is no directory to resolve against | Resolving against the launch directory and recording that | Store them as given |
| Overrides are `--param` flags and an optional parameters file | Nested overrides need a place without a required file | Either alone | Drop either form |

## Known limitations {#limitations}

- One step at a time, one experiment per invocation.
- `discover` runs again on every invocation. A target whose limits
  changed between invocations gets a new check reference; the resolved
  levels do not move.
- `Done` scans the whole results tree on every plan call. A search with
  hundreds of steps over a large tree will want an index.
- A step whose child failed, or left two runs, but whose run or runs
  read back correctly counts as done on the next invocation.
- Tag values that look numeric or boolean come back typed from
  `fabricgym run --tags`. A step tag that is numeric by design must be
  read back as a number by its methodology.
- Percent-of-range levels are comparable across targets only to the
  degree their ranges are. Compare resolved values as well as positions.
- When two packages publish one methodology id, the first registered
  stands and the second is logged and skipped.
- Nothing in core calls a `fabricgym.site_files` entry point; a reply is
  checked only when a caller runs `site_files_problem`.

## Key files {#key-files}

| Path under `fabricgym/` | Holds |
|---|---|
| `methodologies.py` | The public names |
| `_methodologies/values.py` | `Methodology`, `Step`, `Next`, `Done`, `Problem`, `Check` |
| `_methodologies/registry.py` | Discovery from the entry-point group |
| `_methodologies/levels.py` | The three level helpers |
| `_methodologies/target.py`, `step.py` | `Target`, `StepContext` |
| `_methodologies/site_files.py` | The site-files contract |
| `_methodologies/link_failure/definition.py` | The built-in methodology value |

Tests that pin the behaviour, under `tests/unit/methodologies/`:
`test_values.py`, `test_registry.py`, `test_levels.py`,
`test_target.py`, `test_step.py`, `test_site_files.py` and
`test_experiments_public.py`. `demo_methodology.py` there is a small
methodology the runner tests drive.
