---
nav-order: 11
---
# Experiments

An experiment is one named occasion of applying one methodology to one
target: the runs that share its name. `fabricgym experiment create`
writes its record, and `fabricgym experiment run` executes the plan and,
run again, resumes it. This page is how the record, the run loop and the
grouping of runs work, and why. Using them is in the
[Experiments](../../guides/experiments.md) guide; what a methodology is,
in [Methodologies](methodologies.md).

## Purpose {#purpose}

A report over many runs needs runs of several kinds at once: baselines,
one run per sweep step, one per failure location. For that to work
without anyone picking runs by hand, something must launch the whole set
from one definition and something must recognise the set afterwards from
the runs themselves.

The experiment is both. It is launched from its record, and recognised
afterwards by the name its runs are tagged with. The **methodology** is
the reusable procedure; the **experiment** is one occasion of it.

## Shape {#shape}

```mermaid
flowchart LR
    C["experiment create<br/>methodology, name, target, params"] --> REC[("experiments/NAME/<br/>experiment.yaml")]
    M["Methodology<br/>(published by a plugin)"] --> RUN
    REC --> RUN["experiment run NAME"]
    RUN --> S["each pending step:<br/>child process, one run,<br/>tagged experiment=NAME"]
    S --> ST[(results store)]
    ST --> RUN
    RUN -- "plan complete" --> RP["report over the run set"]
    ST --> G["group_experiments:<br/>slots, status, run set"]
    REC --> G
```

The methodology's `plan` function is the only source of steps, and it is
pure: given the parameters, the facts discovered on the target and the
runs already finished, it returns the steps that should exist. Resume,
preview, expected slots and closed-loop searches are all consequences of
calling it again. The experiment adds a name, a target, the resolved
parameters, and a place to keep them.

## The experiment {#experiment}

An experiment is the group of runs that carry one `experiment` tag and
one `fabricgym.methodology` tag. It is not a stored object with a
lifecycle. Its record holds only its definition; everything else is read
from its runs.

| Property | Where it comes from |
|---|---|
| name | The `experiment` tag. The operator's choice; it should say what distinguishes the occasion. |
| methodology | The `fabricgym.methodology` tag |
| target, parameters | The experiment record |
| runs | Every run in the results tree carrying both tags |
| start | The earliest run's start; none while it has no runs |
| status | Computed, below |
| end | None: an experiment is never closed |

**Status is derived, never stored.** It is recomputed whenever it is
read:

```python {.illustrative caption="fabricgym/_methodologies/grouping.py, Experiment.status"}
if self.has_record and not self.members:
    return "created"
if any(m.state == "live" for m in self.members):
    return "running"
if self.members and self.members[0].state == "incomplete":
    return "failed"
if self.planned is None:
    return "complete"
filled = {f.slot.id for f in self.slots if f.candidates}
if self.plan_complete and all(s in filled for s in self.planned):
    return "complete"
return "partial"
```

- `members` is newest first, so `failed` means the *newest* run is
  incomplete.
- There is no end date, because an experiment is resumed by running it
  again, and a complete experiment reopens the moment its plan gains a
  step.
- An experiment tagged by hand has no record and no plan (`planned is
  None`), so it is never `partial`.

Rules between the terms:

- A methodology has many experiments. An experiment belongs to exactly
  one methodology.
- An experiment exists once it has a record or a run. A record with no
  runs is an experiment with the status `created`.
- A run belongs to at most one experiment and fills at most one slot. A
  run with no `experiment` tag belongs to none. A run tagged by hand
  with both tags fits into an experiment like any other.
- The name is unique in a results tree. `create` refuses a name that
  already has a record.

## The values the loop handles {#values}

The vocabulary lives in `fabricgym/_methodologies/values.py` and is
public as `fabricgym.methodologies`. [Methodologies](methodologies.md#values)
describes each; the loop uses these:

| Value | Role in the loop |
|---|---|
| [Step][fabricgym.methodologies.Step] | One run of the plan: a name, a slot, tags, and a `RegisteredWorkload` or `CallbackWorkload` |
| [Next][fabricgym.methodologies.Next] | What `plan` returns: every step that should exist so far, and `complete` |
| [Done][fabricgym.methodologies.Done] | The experiment's finished runs by slot id, oldest first |
| [Problem][fabricgym.methodologies.Problem] | A finding from `validate` or a check; may name a slot |
| `EXPERIMENT_TAG`, `METHODOLOGY_TAG` | `experiment` and `fabricgym.methodology`, stamped by core on every run. A step may not set either. |

## Grouping and filling {#grouping}

**Seam:** a results tree and a methodology registry in, a list of
[Experiment][fabricgym.methodologies.Experiment] out, through
`group_experiments`. Grouping reads manifests, records and event logs
only. It never plans, because planning can need live access to the
target.

**Which runs.** Every run with a manifest and both tags. The
methodology's `run_key` reads the comparability key off a manifest; a
run it maps to `None` is left out. A run naming a methodology that is
not installed is listed with its experiment and no slots.

**Which group.** A group is (methodology id, experiment name,
comparability key). The key separates two experiments that share a name
by mistake: they show as two experiments, not one silent merge. `create`
refuses a reused name, so this guards only runs tagged by hand. A
group's own `key` is a short hash of its name and comparability key,
stable across restarts.

**Which slot.** A [Slot][fabricgym.reporting.Slot] is a role in the
methodology that runs can fill. `slot(manifest)` is the methodology's
reader; a run with no slot is listed in the experiment but never chosen.
Slots are computed per run, not listed up front, because which steps
exist depends on the parameters and on what was discovered on the
target.

- **Candidates:** a slot's finished runs, newest first by the manifest's
  start time, run id breaking ties. Live and incomplete runs are listed
  but cannot fill a slot.
- **Defaults:**

```python {.illustrative caption="fabricgym/_methodologies/grouping.py, FilledSlot.default"}
ids = [m.run_id for m in self.candidates]
return ids[:1] if self.slot.policy == "pick" else ids
```

- **Overrides** are arguments to `Experiment.choose(picks, drops)`: a
  pick names another candidate for a pick slot, a drop leaves a run out
  of a combine slot. One that does not fit raises `SelectionError`.
  Nothing is stored.

| Duplicate | Mechanism |
|---|---|
| A rerun of a suspect or failed run | A **pick** slot: the newest finished run, overridable |
| Deliberate repeats | A **combine** slot: all of them, each removable |
| Another occasion | Another experiment: a different name |
| Another run shape | Another slot: the shape is part of the slot id |

**The run set** is the chosen runs in slot order, then by start time,
and that order reaches the report unchanged. A combine slot does not
average: every run in it joins the run set. Some combined runs must stay
separate, because their run-to-run spread is itself a result; others a
report may want averaged. Only the report's sources know which, so core
never builds a synthetic run.

**Expected slots.** Slots are derived from the runs present, so alone
they cannot say which slot is still missing. `create`, `validate` and
every pass of `run`'s loop append a `plan` event to the event log with
the planned slot ids, whether the plan was complete, and the key it was
made under. Grouping reads the newest.

- A plan that is not complete, such as a search that adds steps as it
  goes, has no fixed slot list. Each pass appends a new `plan` event.
- A report over a partial set renders mostly placeholders, so a viewer
  should offer a report only when the status is `complete`.

**Failure.** A methodology callable (`run_key`, `slot`, `label`) that
raises for one run is logged, and that run is left out; the rest
groups. `records_fingerprint` says when records and logs changed, so a
consumer can cache the result.

## The experiment record {#record}

Every experiment has a directory in the results tree, beside `runs/` and
`reports/`:

| Path under `experiments/<name>/` | Holds |
|---|---|
| `experiment.yaml` | The definition, written by `create`. The first `run` freezes its sweep levels; from then on it does not change. |
| `experiment.jsonl` | The event log, one JSON line per event |
| `logs/<step>.log`, `steps/`, `impairments/` | A log per step, serialised callback-workload steps, generated impairment files |
| `reports/` | The reports generated over the experiment's runs |

```yaml {caption="experiments/clos-a/experiment.yaml"}
methodology: fabricgym.link_failure
experiment: clos-a                  # the `experiment` tag on every run
target: link-failure-clos           # a `fabricgym run --topology` label, or a path
preset: readme-demo                 # optional, informational: the preset it was created from
run_args: []                        # added to every workload step; never --tags
created: <UTC timestamp>
params:                             # the methodology's own parameters, resolved
  cycles: 20
  steady_per_cycle: 5
  nbytes: 8G
  inject_fraction: 0.5
  converge_timeout_s: 90.0
  min_down_s: 1.0
  locations: []
impairments: []                     # optional: applied to every step's run
```

- **`create` writes it; an operator may edit it until the first `run`.**
  `create` prints its path with that note, and `validate` checks an edit.
  A tool that edits it reads the path from
  [ExperimentSetup.path][fabricgym.methodologies.ExperimentSetup.path] and
  checks it as it is typed against
  [record_schema][fabricgym.methodologies.record_schema]: the record's keys,
  with `params` checked against the methodology's model. `created` has no
  type in that schema, because a YAML loader reads the timestamp as a date.
- **The first `run` freezes it.** Before its first step, `run` calls the
  methodology's `resolve(params, facts)`, which replaces every relative
  sweep level with the absolute value it resolves to on this target
  ([sweep levels](methodologies.md#levels)). It writes the result to
  `params` and keeps the operator's original under `requested`. A resume
  uses the frozen values even if the target's limits read differently
  later.
- **From then on the record is locked, by hash.** The first `start`
  event records the SHA-256 of the frozen record's text:

```python {.illustrative caption="fabricgym/_methodologies/events.py, edited_after_first_run"}
first = journal(loaded).first_start_sha256()
if first is None or first == loaded.sha256:
    return None
return (
    f"experiment {loaded.name!r} was edited after its first run; its record no "
    "longer matches the run that froze it. Create a new experiment to change it"
)
```

- **`impairments` are run-scoped conditions.** The list takes the shape
  `fabricgym run --impairments` takes, and every entry's trigger must anchor
  on `run_start`, the one anchor every run has, workload step and callback-workload step
  alike. With no `hold` an entry stays applied until its run ends, so each
  run applies the condition and lifts it, and its `impairments.json` records
  what it was measured under. Core appends the list to whatever a step
  already has: a workload step's documents, or a callback-workload step's list after the
  entry's own, so the methodology never sees it. `check_static` validates it
  beside `requires`, without hardware: each entry parses, its kind is
  installed, its target and parameters pass the kind's check against the
  deployed topology, and its anchor is `run_start`. A name, or a kind and
  target, that a step declares is refused there; one a callback workload builds at
  run time is refused by that run's own validation, failing the step. The
  list is part of the record's text, so the first run freezes it.
- **`preset` is informational.** `create --preset` writes what the preset
  applied into the record; the name only says where it came from.
- `run` and `validate` refuse a locked record with exit 2. An edit
  would change the comparability key and strand the earlier runs and
  the planned slots. A changed experiment takes a new name.
- `params` is validated against the methodology's `params` model. Every
  error names its dotted path, and an unknown key is an error whatever
  the model's own `extra` setting.
- A path in `params`, and a `--target` given as a path, is stored
  absolute. With no authored file there is no directory to resolve
  against, and a run from another directory must still work.
- The name follows the tag-value rules: no comma, `=` or space, and
  nothing `fabricgym run --tags` would read as a number or a boolean. It
  is also a directory name, so it holds no path separator.
- `run_args` may not hold `--tags`: core passes the experiment's own,
  and a second `--tags` would replace them.
- The record holds no status and no end, and no host, credential or
  physical detail. How to reach a host belongs to the site, resolved
  through the target.

**The event log** gets one line per event: `start` (the record's text
and hash, the methodology id, the FabricGym version, the results root),
`plan`, `facts` (their `repr`, for provenance only), `validate`
(warnings), `check`, `step` (name, slot, run id, `ok`, `reason`,
`exit_code`, `started`, `ended`), `report`, `end` (an `outcome`, and for
most failures a `reason`).

- **Resume never reads it to decide what is done.** The store does.
- It is read for two things only: the first `start` event's hash, for
  the lock, and the newest `plan` event, for expected slots.

**Runs go to the standard results tree,** the one `fabricgym run`
writes: `runs/` in the results root, which is `FABRICGYM_RESULTS_ROOT`,
else the installation's setting. The working directory plays no part.
Every command prints the root as `results: <root>`.

## The commands {#cli}

The [`fabricgym experiment`](../../cli/experiment.md) commands are in
`fabricgym/_cli/experiment.py`.

| Command | Does | Touches the target |
|---|---|---|
| `create <methodology>` | Builds the record in memory, validates it as `validate` does, then writes it. Refuses a name that exists. | read-only |
| `validate <name>` | The static checks, then `discover`, `resolve` and `validate`, then every step with its slot and the run that satisfies it or `pending` | read-only |
| `check <name>` | The static part only: the parameters, the target resolving to a deployed fabric, `requires` | no |
| `run <name>` | The static and live checks, then [the loop](#running). Run again, it continues. | yes |
| `step <name> <step> --spec FILE` | Hidden: runs one callback-workload step in this process | yes |

- **A failed `create` keeps the record by default,** so an operator can
  edit it and run `validate` again. `--discard-on-failure` writes
  nothing, for a caller such as a web form that shows the error and
  starts over. Validation happens before the write, so the discard has
  nothing to undo.
- **Preview without a record.** `check` and `validate` take either an
  existing experiment's name, or `create`'s arguments with `--dry-run`.
  A dry run builds the record in memory and writes nothing: no record,
  no event log, no name taken. It refuses a name that already has a
  record, as `create` would.
- **Re-validating a frozen experiment.** `validate` still checks every
  step against the facts `discover` reads now. A problem about a slot
  that already has a finished run is a warning; any other problem
  refuses. A limit that moved is visible without failing a finished
  step, and a pending step never runs at a value the target refuses.
- `check` stays its own command. Its name carries the promise that it
  never contacts a device, for CI or a laptop without lab access.

**Before `create`.** `fabricgym methodology list` names each methodology and
its presets; `fabricgym methodology show <id>` (`--json` for a tool) prints
what `create` would start from:

- the parameters a record must give (`required`) and the defaults of the rest;
- each preset's title, description, suggested fabric, params and impairments,
  as `--preset` writes them;
- the file the methodology is defined in, from
  [methodology_source][fabricgym.methodologies.methodology_source]: the
  module of the entry point that published it, or nothing for one
  registered by hand.

| Exit code | Meaning |
|---|---|
| 0 | `run`: the plan is complete and every step and check passed. `create`, `validate`: the plan is valid, complete or not. |
| 1 | A step, check, plan or report failed, the run crashed, or another run holds the lock |
| 2 | A parameter, target, requirement or name error, or a record edited after its first run; any problem from `create` or `validate` |
| 130 | Interrupted |

## Running {#running}

The loop is `run` in `fabricgym/_methodologies/runner.py`.

1. **Static.** Load the record and the methodology; validate `params`;
   resolve `target` with the resolver `fabricgym run` uses, and refuse
   anything but a fabric in the deployed state; `requires(params,
   topology)` must return nothing.
2. **Live.** `facts = discover(params, target)`; resolve the levels;
   `validate(params, facts)` must return nothing but warnings about
   filled slots. Only then, on the first `run`, freeze the record and
   record `start`. Then `capture` every check: the reference is the
   target's state when this invocation starts, not a vendor default.
3. **Loop.** Scan the store into `Done`, call `plan`, match.
   - Nothing pending and `complete` is true: stop.
   - Nothing pending and `complete` is false: the plan is broken. Fail
     with exit 1, never spin.
   - Otherwise run the pending steps in order, then plan again. A fixed
     sweep needs one pass and one confirming call. A search plans again
     after every step.
4. **Before the first step and after every step,** every check's
   `verify` runs against its reference, retried under its `Settle` while
   every problem is transient. A problem left is a failed check.
5. **A step** runs as a child process, its output in `logs/<step>.log`:
   - a `RegisteredWorkload` as `fabricgym run <workload> --topology <target>
     --tags <tags> [--impairments <file>] <run_args> <args>`, the
     impairments written to `impairments/<step>.yaml`;
   - a `CallbackWorkload` as `fabricgym experiment step <name> <step> --spec
     <file>`, the step serialised to `steps/<step>.json`.
6. **The step passes** when the child exits 0, exactly one new finished
   run carrying this experiment's two tags appeared, and that run reads
   back through `run_key` and `slot` to the plan's key and the step's
   slot. Runs of other experiments finishing in the same store meanwhile
   are not the step's.
7. **Failure policy.** `--on-failure stop` ends the invocation at the
   first failed step. `continue` records the failure and moves on; a
   step that failed in this invocation is not retried until the next, so
   a broken step cannot loop.
8. **Report.** When the plan is complete and the methodology names a
   report, `fabricgym results generate <report>` runs over exactly the
   consumed runs, into `reports/`. A failed report is exit 1; the runs
   stand.

> [!WARNING]
> A failed check stops the invocation even under `continue`. It means
> the target is dirty, and every later run would be polluted.

Whatever a methodology's own code raises (`requires`, `discover`,
`resolve`, `key`, `validate`, `plan`) is a refusal naming it, not a
traceback.

### Done and resume {#done}

**Seam:** the results tree, the experiment and its key in, a `Done` out,
through `scan_done` in `fabricgym/_methodologies/done.py`. A run counts
when:

- its state is `finished`;
- its `experiment` and `fabricgym.methodology` tags are this
  experiment's;
- its `run_key` is the plan's key;
- its `slot` is not `None`.

Live and incomplete runs never count, so a failed run leaves its step
pending. Matching walks the plan in order, and each step consumes the
oldest unconsumed run of its slot:

```python {.illustrative caption="fabricgym/_methodologies/done.py"}
def match(nxt: Next, done: Done) -> list[tuple[Step, DoneRun | None]]:
    left = {slot: list(done[slot]) for slot in done.slots()}
    rows: list[tuple[Step, DoneRun | None]] = []
    for step in nxt.steps:
        pool = left.get(step.slot.id) or []
        rows.append((step, pool.pop(0) if pool else None))
    return rows
```

- Five baseline steps and seven baseline runs leave two runs unconsumed
  and no step pending.
- **Resume state is the results store alone.** There is no state file.
  An interrupted experiment is continued by running it again, and runs
  started by hand count if they carry the tags.

### The run lock and the pinned version {#lock}

`experiment run` holds the installation's run lock, with the experiment
name as its id, from before discovery touches the target to the end of
the report. A second experiment, or a `fabricgym run`, is refused until
it finishes. Its own children are not: a process a run started is part
of that run.

Each child's environment carries:

| Variable | Why |
|---|---|
| `FABRICGYM_RESULTS_ROOT` | The store the runner scans, so the child writes where the parent looks |
| `FABRICGYM_BOOTSTRAP_DIR` | The installation the runner resolved, absolute. Children start in the experiment's directory and never look for an installation themselves. |
| `FABRICGYM_PINNED_VERSION` | The version the runner runs. A child that finds another version installed fails its step: an upgrade mid-experiment stops it, and running again continues on the new version. |

[Installation](installation.md#upgrade-during-run) covers the locks and
the pin.

### Child sessions and interrupts {#interrupts}

- Children start in their own session (`start_new_session=True`). A
  terminal's Ctrl-C reaches only the runner, which forwards exactly one
  SIGINT, so a child's cleanup is not interrupted twice.
- SIGTERM is treated as Ctrl-C, so a supervising process can cancel
  cleanly.
- On either, the runner waits for the child, records `end` with the
  outcome `interrupted`, and exits 130.
- An unexpected exception records `end` with the outcome `crashed` and
  exits 1.
- A fault the child left injected is undone by the impairments ledger on
  the next run against that fabric ([Impairments](impairments.md)).

The target is built as `fabricgym run` builds it. `build_target` refuses
a target that is not deployed, and sets `lab_dir` to the lab hierarchy's
root (`None` for the library), which is where the impairment ledger
lives.

## Example: link failure {#link-failure}

The built-in methodology `fabricgym.link_failure`
(`fabricgym/_methodologies/link_failure/definition.py`) shows each part
at its smallest:

| | |
|---|---|
| Comparability key | `nbytes`, `steady_per_cycle` and `inject_fraction`, joined with a vertical bar. `cycles` and the timeouts stay out, so a longer rerun still compares. |
| Slots | One **pick** slot per failure location. The slot id is the location's slug, stamped as the tag `link_failure.location`. |
| Plan | One `CallbackWorkload("location", ...)` per location, `complete=True`: a fixed sweep |
| Report | `fabricgym.link_failure`, rendered when the plan completes |
| Preset | `readme-demo`: one capped-link cut, written for the shipped Clos |

Running the experiment again runs only the locations with no finished
run. [The Link-Failure Methodology](link-failure.md) has the rest.

## Invariants {#invariants}

- Status, start and membership are derived from runs. Nothing stores
  them.
- The results store is the only resume state.
- Only finished runs fill slots or count as done.
- Every new run is read back through the methodology's own readers
  before its step passes.
- A record never changes after its first `start` event.
- Core never merges or averages runs.

## Decisions {#decisions}

| Decision | Why | Rejected | Reversal |
|---|---|---|---|
| The experiment is the named group of runs; grouping is methodology, name and comparability key | One noun for the occasion, as the operator thinks of it. The key keeps a name reused by mistake from merging two experiments silently. | A second, registered object for the occasion; name alone | Drop the key from the group key |
| Derived start and status; no stored status, no end date | Resume works by running again and the store is the only state. A complete experiment reopens when steps are added. | A stored status with an end event | Add a stored field |
| No authored plan file: `create` writes the record | Methodology, target and parameters stop being hand-assembled. Relative levels remove the lab-specific values that forced a file. A reused name is caught at `create`. | A hand-authored file; flags only, which cannot carry nested parameters | An optional parameters file already covers bulk input |
| Whether `create` keeps a failed record is a flag; the CLI keeps it | A CLI operator iterates on values; a form shows the error and writes nothing | Always keep; always discard | Flip the default |
| The command is `validate` | It validates the experiment and previews its steps | `plan`, which clashes with the methodology's `plan` function | Rename it |
| `check` stays its own command | The name promises no device contact | `validate --offline` | Fold it into `validate` |
| Slots are computed per run | Which steps exist depends on the parameters and the target | A fixed slot list per methodology | Add expected slots to the methodology |
| A combine slot hands over every run | Aggregation differs per source; a baseline's spread must survive | Core averaging the runs | None needed: reports already choose |
| Overrides are call arguments, never stored | Shareable, nothing to go stale, and grouping stays read-only | A stored selection; marking runs excluded | A selection store |
| Only finished runs fill slots | A live or incomplete run has no complete result to read | Including them with a warning | None |
| Expected slots come from the newest `plan` event, appended by `create`, `validate` and every pass of `run` | A reader of the tree has no plan and no access to the target. A search grows its plan, so only a rewritten plan can ever be complete. | Planning while grouping; a stored status; a plan written once at `create` | Write it at `create` only |
| Every run is read back through `run_key` and `slot` | Catches tag typos and reader/planner disagreement at the first run | A core-owned identity schema | See [Methodologies](methodologies.md#decisions) |
| The tags are `experiment` and `fabricgym.methodology` | Tags match the concepts in the code; a run outside an experiment has none | A per-run tag naming the run itself | None |
| The name is required and refused if it exists | An unnamed launch would adopt every earlier occasion's runs | An optional name | None |
| Runs with no `experiment` tag belong to no experiment | No compatibility with untagged runs is needed | Grouping them by key into one implicit experiment | Group untagged runs by key |
| A failed check stops even under `continue` | A dirty target pollutes every later run | Honouring `continue` | A per-check policy |
| A record with no runs is an experiment, status `created` | A just-created experiment, or one kept after a failed validation, would otherwise appear nowhere | Listing run groups only | Drop the value |
| The record is editable until the first `run`, then locked by its hash | An edit after runs exist changes the comparability key and strands the earlier runs | Editing freely; warning on a changed hash; forking a new name automatically | Allow edits that leave the key unchanged |
| A frozen experiment is re-validated in full; a filled slot's problem warns, any other refuses | A moved limit is shown without failing a finished step | Checking only pending steps; refusing on any problem | Refuse on any problem |
| The record holds an `impairments` list, added to every step's run | Any methodology gets background conditions, such as a rate cap, without a parameter of its own, and the record is already the definition. A methodology that must own its conditions still builds them in its callback workload. | A `link_failure` parameter | Drop the field |
| Record impairments are run-scoped and anchor on `run_start` only | Every run has that anchor, each run records the condition it was measured under, and applying per run is cheap on containerlab | Experiment-scoped impairments held across runs: they need experiment-owned ledger entries, inherited records and a resume rule | Add an experiment-boundary scope |
| The record's impairments are merged after the step's, not substituted | The methodology's own fault and the operator's conditions both apply, and the methodology never sees the extra entries | Replacing the step's impairments | None |
| `create --preset` copies the preset into the record; the name is informational | The record stays the whole definition, and a later release of the preset changes no existing experiment | Storing only the name and resolving it at run time | Store the name and resolve it when the record is read |
| `check` and `validate` take `create`'s arguments with `--dry-run` | A preview before an experiment exists never occupies a name | Creating then discarding a record | Drop the flag |

## Known limitations {#limitations}

- One step at a time, one experiment per invocation. The run lock stops
  a second run in the same installation; nothing stops two installations
  driving one fabric.
- `discover` runs again on every invocation, so a long resume pays for
  it each time, and a target whose limits changed gets a new check
  reference. The frozen levels do not move.
- `scan_done` scans the whole results tree on every plan call, and
  grouping reads the whole tree. At thousands of runs both want an
  index.
- A step whose child failed, or left two runs, but whose run or runs are
  finished and read back correctly counts as done on the next
  invocation: the store is the only resume state.
- Closing the terminal kills the runner. The running step continues in
  its own session, and its run, if it finishes, is adopted on resume.
- Planned slots are those of the latest `plan` event. If the
  methodology's plan changes between invocations, the newest wins.
- Tag values that look numeric or boolean come back typed from
  `fabricgym run --tags`. A name such as `42` is refused at `create`; a
  step tag that is numeric by design must be read back as a number by
  its methodology.
- An experiment run under two installations uses two stores, and the
  second finds none of the first's runs done.
- The CLI always resolves the target's lab hierarchy, so a target with
  no credentials is still refused when several lab dirs are configured
  and nothing picks one. `fabricgym run` resolves the lab only when it
  needs it.
- An experiment tagged by hand has no record, so it has no planned
  slots.

## Key files {#key-files}

| Path under `fabricgym/` | Holds |
|---|---|
| `_methodologies/record.py` | The record: build, write, load, freeze |
| `_methodologies/events.py` | The event log and the lock |
| `_methodologies/runner.py` | `prepare`, `preview`, the loop, the child executor |
| `_methodologies/done.py` | `scan_done`, `match`, `read_back` |
| `_methodologies/checks.py` | Capture, verify and settle |
| `_methodologies/step.py` | The callback-workload step's child side |
| `_methodologies/grouping.py`, `_reporting/slots.py` | Grouping, status, `Slot` |
| `_cli/experiment.py` | The commands and `build_target` |

Tests that pin the behaviour, under `tests/unit/methodologies/`:
`test_record.py`, `test_events.py`, `test_runner.py`, `test_done.py`,
`test_checks.py`, `test_step.py`, `test_grouping.py` and
`test_target.py`; the CLI in `tests/unit/cli/test_experiment_cli.py`.
The runner tests use a fake child executor over a synthetic results
tree, so they need no lab.
