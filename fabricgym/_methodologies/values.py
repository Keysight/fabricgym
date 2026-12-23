"""The methodology vocabulary (docs/site/contributing/design/experiments.md#values)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from pydantic import BaseModel

from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._reporting.slots import Slot

if TYPE_CHECKING:
    from fabricgym._methodologies.step import StepContext
    from fabricgym._methodologies.target import Target

METHODOLOGY_TAG = "fabricgym.methodology"
"""The run tag (`fabricgym.methodology`) core stamps on every run a methodology launches.

Since: v1.0.0
"""
EXPERIMENT_TAG = "experiment"
"""The run tag (`experiment`) core stamps with the experiment's name on every run it launches.

Since: v1.0.0
"""
RESERVED_TAGS = frozenset({EXPERIMENT_TAG, METHODOLOGY_TAG})
_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
_PRESET_NAME = re.compile(r"^[A-Za-z0-9_-]+$")

Manifest = Mapping[str, Any]
P = TypeVar("P", bound=BaseModel)
F = TypeVar("F")


class MethodologyError(ValueError):
    """A methodology value, step or plan is malformed; the message names it.

    Since: v1.0.0
    """


def check_tag_value(where: str, value: str) -> None:
    if not value or any(c in value for c in ",= "):
        raise MethodologyError(f"{where}: {value!r} is a run tag value, so no comma, '=' or space")


def refuse_tags_flag(where: str, args: Sequence[str]) -> None:
    """Raise if `args` holds `--tags`: core passes the experiment's own, and a second replaces them."""
    for arg in args:
        if arg == "--tags" or arg.startswith("--tags="):
            raise MethodologyError(
                f"{where}: {arg!r}: core passes the experiment's own --tags to every step, "
                "and a second --tags would replace them"
            )


@dataclass(frozen=True)
class RegisteredWorkload:
    """A step that runs a workload with command-line style arguments.

    The runner turns it into a child `fabricgym run <workload> --topology <target>
    --tags <tags> [--impairments <file>] <run_args> <args>`, where the target and
    `run_args` come from the experiment record and the tags from the [Step][]. Use it for
    any workload `fabricgym run` already knows; use [CallbackWorkload][] when the step
    needs Python around the trial loop instead.

    Raises:
        MethodologyError: `args` holds `--tags`.

    Since: v1.0.0
    """

    workload: str
    """The workload name `fabricgym run` takes, such as `"traffic"`."""
    args: tuple[str, ...] = ()
    """Extra command-line arguments, placed after core's own flags and the
    record's `run_args`. Never `--tags`, which is refused: a second `--tags` would
    replace the experiment's tags and the run would then fail read-back."""

    def __post_init__(self) -> None:
        refuse_tags_flag(f"workload {self.workload!r} args", self.args)


@dataclass(frozen=True)
class CallbackWorkload:
    """A step that runs one of the methodology's own callback workloads with JSON arguments.

    The runner writes the step to `steps/<name>.json` and starts a child
    `fabricgym experiment step`, which looks `name` up in
    [`Methodology.callback_workloads`][fabricgym.methodologies.Methodology] and calls it with a
    [StepContext][] and `args`. Use it when a step needs Python around the trial
    loop (setup, a fault fired from inside the trial); use [RegisteredWorkload][] when
    `fabricgym run` can run the step as it is.

    Raises:
        MethodologyError: `args` holds a value `json.dumps` refuses.

    Since: v1.0.0
    """

    name: str
    """The key in [`Methodology.callback_workloads`][fabricgym.methodologies.Methodology] of the
    function the child calls. An unknown key fails the step in the child, not
    when the plan returns it."""
    args: Mapping[str, Any] = field(default_factory=dict)
    """The callback workload's second argument. JSON values only, because the step crosses a
    process boundary: a tuple comes back as a list."""

    def __post_init__(self) -> None:
        try:
            json.dumps(dict(self.args))
        except (TypeError, ValueError) as exc:
            raise MethodologyError(
                f"callback workload {self.name!r}: args must be JSON values ({exc})"
            ) from None


@dataclass(frozen=True)
class Step:
    """One run of a plan: name, slot, tags, what to run and the impairments to hold.

    A plan returns steps inside a [Next][]; the runner matches each against the
    finished runs of its slot and runs only the ones left pending. A step is one
    run of today's kinds, executed in its own child process. The step passes
    when the child exits 0 and exactly one new finished run of this experiment
    appeared that reads back, through the methodology's `run_key` and `slot`, as
    the plan's key and this step's slot id.

    Raises:
        MethodologyError: `name` has a character outside letters, digits, `_`,
            `.` and `-`; a tag key is one core stamps itself (`experiment`,
            [METHODOLOGY_TAG][]); or a tag value holds a comma, `=` or a space.

    Since: v1.0.0
    """

    name: str
    """Unique within one [Next][]; names the step's log (`logs/<name>.log`) and
    its generated files. Letters, digits, `_`, `.` and `-` only."""
    slot: Slot
    """The [Slot][fabricgym.reporting.Slot] whose runs satisfy this step. Several
    steps with one slot id are repeats: each consumes one run of that slot,
    oldest first."""
    tags: Mapping[str, str]
    """Run tags stamped on the step's run beside the `experiment` and
    [METHODOLOGY_TAG][] tags core adds; the methodology's `slot` reader must read
    this slot back from them. Values follow `fabricgym run --tags`, so a
    numeric- or boolean-looking value comes back typed."""
    run: RegisteredWorkload | CallbackWorkload
    """What the child process runs."""
    impairments: tuple[Mapping[str, Any], ...] = ()
    """Impairment documents held during the run, each an entry of an
    `impairments.yaml` `impairments:` list, unchanged. They are validated as
    [ImpairmentSpec][fabricgym.impairments.ImpairmentSpec] when the step runs; a
    document that does not validate fails that step, not the plan."""

    def __post_init__(self) -> None:
        if not _NAME.match(self.name):
            raise MethodologyError(f"step name {self.name!r}: use letters, digits, '_', '.', '-'")
        for key, value in self.tags.items():
            if key in RESERVED_TAGS:
                raise MethodologyError(f"step {self.name}: tag {key!r} is stamped by core")
            check_tag_value(f"step {self.name} tag {key}", str(value))


@dataclass(frozen=True)
class Next:
    """What a plan returns: the next steps, and whether the methodology is complete.

    A plan returns every step that should exist so far, including those already
    satisfied; the runner works out which are pending. A fixed sweep returns all
    of its steps with `complete=True`. A search returns what it has decided so
    far with `complete=False`, and the runner plans again after each step it
    runs. Returning no pending step while `complete` is False is a broken plan
    and fails the experiment rather than looping.

    Raises:
        MethodologyError: two steps share a name.

    Since: v1.0.0
    """

    steps: tuple[Step, ...]
    """Every step that should exist so far, in the order they run."""
    complete: bool
    """True when no step beyond these will ever be added. False makes the runner
    call the plan again after every step."""

    def __post_init__(self) -> None:
        seen: set[str] = set()
        for step in self.steps:
            if step.name in seen:
                raise MethodologyError(f"the plan returned step {step.name!r} twice")
            seen.add(step.name)


@dataclass(frozen=True)
class DoneRun:
    """One finished run: its id, directory and manifest.

    A plan reads these from [Done][]; a search reads its earlier results off
    `manifest` or the files under `path`.

    Since: v1.0.0
    """

    run_id: str
    """The run's id in the results store."""
    path: Path
    """The run's directory in the results store; its `manifest.json` is what
    the report is generated over."""
    manifest: Manifest
    """The run's parsed `manifest.json`; its tags are under `"tags"`."""


class Done:
    """An experiment's finished runs by slot id, oldest first.

    The third argument of a methodology's `plan`. The runner builds it from the
    results store: a run counts when its state is `finished`, its `experiment` and
    `fabricgym.methodology` tags are this experiment's (the experiment's name and its
    methodology's id), its `run_key` equals the experiment's key and its
    `slot` is not None. Live and failed runs never count, so a failed step stays pending.
    `done[slot_id]` is that slot's runs (empty when there are none), iterating
    yields every run slot by slot, and `len()` counts them all.

    Example:
        ```python
        from fabricgym import methodologies

        def plan(params, facts, done: methodologies.Done) -> methodologies.Next:
            tried = {run.manifest["tags"]["rate"] for run in done}
            ...
        ```

    Since: v1.0.0
    """

    def __init__(self, runs: Mapping[str, Sequence[DoneRun]]) -> None:
        self._runs = {k: tuple(v) for k, v in runs.items()}

    def __getitem__(self, slot_id: str) -> tuple[DoneRun, ...]:
        return self._runs.get(slot_id, ())

    def __iter__(self) -> Iterator[DoneRun]:
        for runs in self._runs.values():
            yield from runs

    def __len__(self) -> int:
        return sum(len(v) for v in self._runs.values())

    def slots(self) -> list[str]:
        """The slot ids with at least one run, in the order they were given."""
        return list(self._runs)


@dataclass(frozen=True)
class Problem:
    """One finding from a check or from a methodology's `validate`; `transient` ones are retried under the check's `Settle`.

    A [Check][]'s `verify` and a methodology's `validate` return these. Any
    problem a check leaves after settling stops the experiment, whatever the
    run's `--on-failure`: a dirty target would pollute every later run.

    Since: v1.0.0
    """

    text: str
    """What is wrong, naming the node, such as
    `"gpu-host-0: GPU 2 power limit 200 W, reference 400 W"`. Printed and
    recorded prefixed with the check's name."""
    transient: bool = False
    """True when the problem may clear on its own (an idle clock still falling
    after a restore). The check is retried only while every problem it found is
    transient."""
    slot: str | None = None
    """from `validate`: the slot id of the step the problem is about; core warns instead of refusing when that slot already has a finished run"""


@dataclass(frozen=True)
class Settle:
    """How many times, and how long apart, a check is retried before its problems stand.

    The default, no retries, makes the first verification final.

    Since: v1.0.0
    """

    retries: int = 0
    """How many extra verifications to try after the first, while every problem
    is [transient][fabricgym.methodologies.Problem]."""
    wait_s: float = 0.0
    """Seconds to wait before each retry."""


@dataclass(frozen=True)
class Check(Generic[P]):
    """A check a methodology runs against its target: `capture` a reference, `verify` against it, with a `Settle` policy.

    The reference is the target's state when the experiment starts, not a vendor
    default, so verifying asks "is the target back where it began?". A capture
    that raises stops the experiment before any step; a verify that raises counts
    as one non-transient [Problem][], so an unreachable host is a failed check.

    Since: v1.0.0
    """

    name: str
    """Names the check in output and in the experiment record, and keys its
    reference."""
    capture: Callable[[Any, P], Any]
    """`(target, params) -> reference`: called once per invocation, before the
    first step, with the [Target][] and the validated parameters. The reference
    can be any value; only `verify` reads it."""
    verify: Callable[[Any, P, Any], list[Problem]]
    """`(target, params, reference) -> problems`: called before the first step
    and after every step. An empty list means the target is clean."""
    settle: Settle = Settle()
    """The retry policy for transient problems."""


def no_requirements(params: Any, topology: DeployedTopology) -> list[str]:
    """A `requires` that asks nothing of the topology.

    The default for [`Methodology.requires`][fabricgym.methodologies.Methodology].

    Args:
        params: The validated parameters; ignored.
        topology: The target's deployed topology; ignored.

    Returns:
        An empty list: every deployed fabric is acceptable.

    Since: v1.0.0
    """
    return []


def as_given(params: P, facts: Any) -> P:
    """A `resolve` that changes nothing.

    The default for [`Methodology.resolve`][fabricgym.methodologies.Methodology].
    A custom `resolve` must return the parameters with every relative sweep level
    replaced by its absolute value. Leave an absolute value as it is: after the
    first run freezes the record, `resolve` sees only absolute values.

    Args:
        params: The validated parameters.
        facts: What `discover` returned, or None; ignored.

    Returns:
        `params`, unchanged.

    Since: v1.0.0
    """
    return params


def no_problems(params: Any, facts: Any) -> list[Problem]:
    """A `validate` that finds nothing wrong.

    The default for [`Methodology.validate`][fabricgym.methodologies.Methodology].

    Args:
        params: The validated parameters; ignored.
        facts: What `discover` returned, or None; ignored.

    Returns:
        An empty list: the parameters suit any target.

    Since: v1.0.0
    """
    return []


@dataclass(frozen=True)
class Preset:
    """A named starting point for an experiment of one methodology.

    Published in [Methodology.presets][fabricgym.methodologies.Methodology].
    `fabricgym experiment create --preset NAME` starts the record from it: its
    `params` over the parameter model's defaults (a `--params` file and `--param`
    flags then override them) and its `impairments`, unless `--impairments`
    gives a list, which replaces them. The record keeps the preset's name, for
    information only: what was applied is in the record itself.

    Raises:
        MethodologyError: `name` is empty or holds anything but letters, digits,
            `-` and `_`.

    Since: v1.0.0
    """

    name: str
    """Unique among the methodology's presets; what `--preset` takes. Letters,
    digits, `-` and `_`."""
    title: str
    """The human name `fabricgym methodology list` and a viewer's button show."""
    description: str
    """What the preset sets up and why, in a sentence or two."""
    params: Mapping[str, Any] = field(default_factory=dict)
    """Parameter values over the parameter model's defaults, merged key by key."""
    impairments: tuple[Mapping[str, Any], ...] = ()
    """Impairment documents recorded in the experiment and added to every run,
    each in the shape `fabricgym run --impairments` takes."""
    fabric: str | None = None
    """A shipped fabric spec the preset was written for, relative to `fabric/`
    (such as `"examples/link-failure-clos.yaml"`). Advice only: the target is
    still the operator's, and `requires` decides whether it suits."""

    def __post_init__(self) -> None:
        if not _PRESET_NAME.match(self.name):
            raise MethodologyError(f"preset name {self.name!r}: letters, digits, '-' and '_' only")


@dataclass(frozen=True)
class Methodology(Generic[P, F]):
    """A named methodology: parameters, plan, requirements and checks.

    The value a plugin publishes through the `fabricgym.methodologies` entry-point
    group (a list or tuple publishes several). An operator applies it as an
    experiment: `fabricgym experiment create` records its `id`, an experiment
    name, a target fabric and `params`, and `fabricgym experiment check |
    validate | run` take the experiment by name. Core does the rest: it validates
    the parameters, refuses a target `requires` or `validate` objects to, runs
    the steps `plan` returns as child processes, reads every new run back
    through `run_key` and `slot`, runs the checks around each step, resumes from
    the results store and generates `report` over the finished runs. `P` is the
    parameter model and `F` the type `discover` returns.

    Every callable here runs in the launching process except the `callback_workloads`
    entries, which run in a step's child process.

    Raises:
        MethodologyError: `id` is empty or contains a space, `params` is not
            a pydantic model class, or two `presets` share a name.

    Example:
        ```python
        from pydantic import BaseModel

        from fabricgym import methodologies, reporting


        class Params(BaseModel):
            streams: list[int]


        def _slot(manifest):
            # `fabricgym run --tags` stores "4" as 4.0, and the plan's own tags
            # hold "4"; int(float(...)) reads both as 4
            n = (manifest.get("tags") or {}).get("sweep.streams")
            if n is None:
                return None
            n = int(float(n))
            return reporting.Slot(f"streams-{n}", f"{n} streams", "pick", (n,))


        def _plan(params, facts, done):
            steps = []
            for n in params.streams:
                tags = {"sweep.streams": str(n)}
                steps.append(
                    methodologies.Step(
                        name=f"streams-{n}",
                        slot=_slot({"tags": tags}),
                        tags=tags,
                        run=methodologies.RegisteredWorkload("traffic", ("--parallel", str(n))),
                    )
                )
            return methodologies.Next(tuple(steps), complete=True)


        METHODOLOGY = methodologies.Methodology(
            id="example.stream_sweep",
            title="Stream sweep",
            params=Params,
            key=lambda params, target: "sweep",
            run_key=lambda m: "sweep" if "sweep.streams" in (m.get("tags") or {}) else None,
            slot=_slot,
            label=lambda m: "Stream sweep",
            plan=_plan,
        )
        ```

    Since: v1.0.0
    """

    id: str
    """Unique among installed methodologies; what an experiment record's
    `methodology` names, and the value of the [METHODOLOGY_TAG][] tag on every
    run. Non-empty, no spaces; by convention dotted, such as
    `"vendor.package.name"`."""
    title: str
    """The human name `fabricgym methodology list` and the experiment page show."""
    params: type[P]
    """The pydantic model an experiment record's `params` is validated against; its JSON
    schema is the methodology's parameter form."""
    key: Callable[[P, Target], str]
    """`(params, target) -> key`: the comparability key every run of this plan
    must have. It may read the [Target][] (a hardware identity, say). Leave
    incidental inputs out of it, so runs that differ only in them still compare
    and are reused."""
    run_key: Callable[[Manifest], str | None]
    """`(manifest) -> key`: the same key read off a run's manifest, or None for
    a run that is not this methodology's. A run counts only when it equals
    `key(params, target)`. It must also read runs made before the methodology existed,
    if those should count."""
    slot: Callable[[Manifest], Slot | None]
    """`(manifest) -> slot`: the [Slot][fabricgym.reporting.Slot] a run fills,
    or None when it fills none. Must return the [Step][]'s slot id for the run
    of that step, which every new run is checked against."""
    label: Callable[[Manifest], str]
    """`(manifest) -> label`: an experiment group's name, from any of its runs;
    shown by a viewer."""
    plan: Callable[[P, F, Done], Next]
    """`(params, facts, done) -> Next`: every step that should exist given the
    parameters, the discovered facts (None without `discover`) and the finished
    runs. The only source of steps. Keep it pure: it is called for previews and
    again on every pass of the run loop."""
    report: str | None = None
    """The report id `fabricgym results generate` runs over the consumed runs
    once the plan is complete. None: no report, and the experiment page has no report link."""
    requires: Callable[[P, DeployedTopology], list[str]] = no_requirements
    """`(params, topology) -> problems`: what the methodology needs of the
    target's deployed topology, checked without touching hardware. Any problem
    refuses the target."""
    discover: Callable[[P, Any], F] | None = None
    """`(params, target) -> facts`: reads live facts off the [Target][] before
    planning, on every invocation. None: facts are None. Raising refuses the
    target."""
    resolve: Callable[[P, F], P] = as_given
    """`(params, facts) -> params`: return the parameters with every relative
    sweep level replaced by its absolute value. Leave an absolute value as it is:
    after the first run freezes the record, `resolve` sees only absolute values."""
    validate: Callable[[P, F], list[Problem]] = no_problems
    """`(params, facts) -> problems`: parameters the discovered target cannot
    honour, such as a power limit below a board's floor. Any problem refuses the
    target; each may name the `slot` of the step it is about."""
    checks: tuple[Check[P], ...] = ()
    """The checks verified before the first step and after every step."""
    callback_workloads: Mapping[str, Callable[[StepContext, Mapping[str, Any]], None]] = field(
        default_factory=dict
    )
    """The callback workloads [CallbackWorkload][] steps name: each is called in the step's child
    process with a [StepContext][] and the step's `args`, and must call
    [`StepContext.run_trials`][fabricgym.methodologies.StepContext.run_trials]
    exactly once. Facts are not passed: derive what is needed from the args and
    the topology."""
    presets: tuple[Preset, ...] = ()
    """Named starting points `fabricgym experiment create --preset` applies; names
    unique within the methodology."""

    def __post_init__(self) -> None:
        if not self.id or " " in self.id:
            raise MethodologyError(f"methodology id {self.id!r}: non-empty, no spaces")
        if not (isinstance(self.params, type) and issubclass(self.params, BaseModel)):
            raise MethodologyError(f"methodology {self.id}: params must be a pydantic model class")
        seen: set[str] = set()
        for preset in self.presets:
            if preset.name in seen:
                raise MethodologyError(
                    f"methodology {self.id}: preset {preset.name} is defined twice"
                )
            seen.add(preset.name)


def step_to_dict(step: Step) -> dict[str, Any]:
    """A `Step` as a JSON-safe dict.

    The form a callback-workload step crosses the process boundary in: the runner writes it
    to `steps/<name>.json` and the child rebuilds it with [step_from_dict][].
    `run` carries a `kind` of `"workload"` or `"trial"`, the values stored records
    already use for [RegisteredWorkload][] and [CallbackWorkload][].

    Args:
        step: The step to serialise.

    Returns:
        A dict of JSON values with keys `name`, `slot`, `tags`, `run` and
        `impairments`.

    Since: v1.0.0
    """
    run: dict[str, Any] = (
        {"kind": "workload", "workload": step.run.workload, "args": list(step.run.args)}
        if isinstance(step.run, RegisteredWorkload)
        else {"kind": "trial", "entry": step.run.name, "args": dict(step.run.args)}
    )
    s = step.slot
    return {
        "name": step.name,
        "slot": {"id": s.id, "label": s.label, "policy": s.policy, "order": list(s.order)},
        "tags": dict(step.tags),
        "run": run,
        "impairments": [dict(i) for i in step.impairments],
    }


def step_from_dict(data: Mapping[str, Any]) -> Step:
    """Rebuild a `Step` from `step_to_dict`'s JSON-safe form.

    How a callback-workload step's child process gets its step back without re-planning.
    The round trip returns an equal step, except that tuples inside callback-workload
    `args` come back as lists.

    Args:
        data: A dict as [step_to_dict][] returns it, typically parsed back from
            JSON.

    Returns:
        The step, validated as when the plan built it.

    Raises:
        KeyError: A required key is missing.
        MethodologyError: The rebuilt step, slot or run is invalid.

    Since: v1.0.0
    """
    r = data["run"]
    run: RegisteredWorkload | CallbackWorkload = (
        RegisteredWorkload(r["workload"], tuple(r["args"]))
        if r["kind"] == "workload"
        else CallbackWorkload(r["entry"], r["args"])
    )
    s = data["slot"]
    try:
        slot = Slot(s["id"], s["label"], s["policy"], tuple(s["order"]))
    except MethodologyError:
        raise
    except ValueError as exc:
        raise MethodologyError(f"step {data['name']!r}: {exc}") from None
    return Step(
        data["name"],
        slot,
        data["tags"],
        run,
        tuple(data["impairments"]),
    )
