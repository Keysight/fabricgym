"""One callback-workload step, in the child process (`fabricgym experiment step`)."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fabricgym._application.orchestrator import TelemetryManager
from fabricgym._domain.impairments.spec import ImpairmentSpec
from fabricgym._domain.telemetry import TelemetryConfig
from fabricgym._methodologies.record import LoadedExperiment
from fabricgym._methodologies.target import Target
from fabricgym._methodologies.values import (
    EXPERIMENT_TAG,
    METHODOLOGY_TAG,
    CallbackWorkload,
    Step,
    step_from_dict,
)


def _trials_run(trial: Any, **kwargs: Any) -> Any:
    from fabricgym._application.trials import run_trials

    return run_trials(trial, **kwargs)


def full_tags(loaded: LoadedExperiment, step: Step) -> dict[str, str]:
    return {
        **dict(step.tags),
        EXPERIMENT_TAG: loaded.name,
        METHODOLOGY_TAG: loaded.methodology.id,
    }


def parse_impairments(step: Step) -> list[ImpairmentSpec]:
    return [ImpairmentSpec.model_validate(dict(i)) for i in step.impairments]


def record_impairments(loaded: LoadedExperiment) -> list[ImpairmentSpec]:
    """The experiment record's impairment documents, parsed."""
    return [ImpairmentSpec.model_validate(dict(i)) for i in loaded.record.impairments]


@dataclass
class StepContext:
    """What a callback workload receives: the target, validated parameters, the step and `run_trials`, which fills in topology, storage and tags.

    Core builds it in the step's child process (`fabricgym experiment step`) and
    passes it, with the step's `args`, to the callback workload a [CallbackWorkload][] names. It
    must call `run_trials` exactly once: a step is one run, and a callback
    workload that returns without calling it fails the step.

    Example:
        ```python
        from collections.abc import Mapping
        from typing import Any

        from fabricgym import methodologies


        def location_entry(ctx: methodologies.StepContext, args: Mapping[str, Any]) -> None:
            def trial(context):
                ...  # one repetition against ctx.target.topology

            ctx.run_trials(trial, name=f"fail-{args['location']}", repetitions=3)
        ```

    Since: v1.0.0
    """

    target: Target
    """The fabric the experiment record names, rebuilt in the child."""
    params: Any
    """The methodology's validated parameters: an instance of its `params` model."""
    step: Step
    """The step being run, rebuilt from its JSON form."""
    tags: dict[str, str]
    """The run tags to stamp: the step's own plus the `experiment` and
    [METHODOLOGY_TAG][] tags core adds. `run_trials` applies them."""
    impairments: list[ImpairmentSpec]
    """The step's impairment documents, parsed. Empty when the step holds
    none."""
    called: bool = field(default=False, init=False)
    """Whether `run_trials` has been called; set by it, read by core afterwards
    to fail a callback workload that never ran its trial."""
    extra_impairments: list[ImpairmentSpec] = field(default_factory=list)
    """The experiment record's impairments, parsed, which `run_trials` adds to
    the run after the step's or the callback workload's own. Empty when the record holds
    none. The callback workload need not pass them on; a name or a kind and target that its
    own impairment shares with one of them fails the run's validation."""

    telemetry: TelemetryConfig | None = None
    """The telemetry configuration `run_trials` hands to `fabricgym.trials.run`.
    `fabricgym experiment step` sets it, as `fabricgym run` does; None (the
    default, for an embedder that passes nothing) leaves telemetry off."""
    telemetry_manager: TelemetryManager | None = None
    """The telemetry manager `run_trials` hands to `fabricgym.trials.run`
    alongside `telemetry`; telemetry runs only when both are set."""

    def run_trials(self, trial: Any, *, name: str, repetitions: int, **kwargs: Any) -> Any:
        """Run the step's one run: [`fabricgym.trials.run`][fabricgym.trials.run] with the step filled in.

        Core supplies the target's topology, the standard results repository,
        the tags, the impairments, the lab directory and the credential store.
        Tags passed in `kwargs` are merged under the step's, which win, so the
        run always reads back as this step. Impairments passed in `kwargs`
        replace the step's (a callback workload that builds its own, such as a fault
        fired from inside the trial); an empty list runs with none of its own, and
        omitting them or passing None uses the step's. Whichever of those
        applies, the experiment record's impairments are added after them, so
        even an empty list still runs the record's: the callback workload does not see or
        pass them.

        Args:
            trial: The trial callable, as `fabricgym.trials.run` takes it.
            name: The run's name.
            repetitions: How many repetitions of `trial` to run.
            **kwargs: Any other `fabricgym.trials.run` argument except
                `topology`, `storage`, `lab_dir` and `credential_store`, which
                core fills in. `telemetry` and `telemetry_manager` default to
                the context's; pass them here to override.

        Returns:
            What `fabricgym.trials.run` returns.

        Raises:
            RuntimeError: It was already called for this step.
        """
        if self.called:
            raise RuntimeError(f"step {self.step.name}: run_trials called twice; a step is one run")
        self.called = True
        from fabricgym._infrastructure.storage.filesystem import FileSystemRepository

        # The callback workload's own tags join the step's; the step's (identity, experiment,
        # methodology) win, so read-back cannot be defeated. A callback workload that builds
        # its own impairment specs (a manual trigger fired from the trial) passes
        # them, an empty list for none; otherwise the step's documents are used.
        tags = {**dict(kwargs.pop("tags", None) or {}), **self.tags}
        impairments = kwargs.pop("impairments", None)
        if impairments is None:
            impairments = [*self.impairments, *self.extra_impairments] or None
        else:
            impairments = [*impairments, *self.extra_impairments]
        return _trials_run(
            trial,
            topology=self.target.topology,
            name=name,
            repetitions=repetitions,
            storage=FileSystemRepository(),
            tags=tags,
            impairments=impairments,
            lab_dir=self.target.lab_dir,
            credential_store=self.target.credential_store,
            **{
                "telemetry": self.telemetry,
                "telemetry_manager": self.telemetry_manager,
                **kwargs,
            },
        )


def _fail(message: str) -> int:
    # The parent captures the child's output into the step log; stderr lands there
    # whether or not logging is configured.
    print(f"error: {message}", file=sys.stderr)
    return 1


def run_step(
    loaded: LoadedExperiment,
    target: Target,
    spec_path: Path,
    *,
    telemetry: TelemetryConfig | None = None,
    telemetry_manager: TelemetryManager | None = None,
) -> int:
    step = step_from_dict(json.loads(Path(spec_path).read_text()))
    if not isinstance(step.run, CallbackWorkload):
        return _fail(f"step {step.name} is not a callback-workload step")
    entry = loaded.methodology.callback_workloads.get(step.run.name)
    if entry is None:
        return _fail(
            f"methodology {loaded.methodology.id} has no callback workload {step.run.name!r}"
        )
    ctx = StepContext(
        target,
        loaded.params,
        step,
        full_tags(loaded, step),
        parse_impairments(step),
        extra_impairments=record_impairments(loaded),
        telemetry=telemetry,
        telemetry_manager=telemetry_manager,
    )
    entry(ctx, step.run.args)
    if not ctx.called:
        return _fail(
            f"step {step.name}: callback workload {step.run.name!r} never called run_trials"
        )
    return 0
