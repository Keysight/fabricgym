"""Callback workload — run a user-supplied per-trial callable under
FabricGym's trial loop.

This is the engine-agnostic seam of the sonic-mgmt integration's
"bring your own snappi test" surface (architecture doc, Traffic
generation): the test owns one-time traffic setup and hands FabricGym a
callable that runs one trial and returns a flat mapping of metric name
-> number. FabricGym owns the trial loop, adaptive sampling, per-metric
statistics, and artifacts. The callable takes no arguments, or one
argument to receive a ``TrialContext`` (repetition index +
``save_artifact``). ``jct_seconds`` is the one reserved key — it drives
adaptive-sampling convergence and ``WorkloadMetrics.jct_seconds``; when
absent, the trial's wall-clock time is used.

A trial whose engine already reports in FabricGym's results format (an
engine-run sweep, say, with its own per-size rows and artifacts) may
return a :class:`WorkloadResult` instead. Its metrics become the run's
metrics as they are and its ``plugins`` blocks sit beside the callback's,
so the run is the same shape the engine's own workload plugin would have
stored. That is only defined for a run's one fixed repetition: there is
no meaning for merging several engines' sweeps, so any other run refuses.

Not CLI-invocable: a callable cannot arrive via CLI flags, so the
definition registers through :func:`register_callback_definition`
(called by ``fabricgym._application.trials``) rather than a pyproject
entry point, and ``runner_factory`` fails loudly pointing at
``run_trials()``.
"""

from __future__ import annotations

import contextlib
import inspect
import tempfile
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from statistics import fmean
from typing import Any, cast

import structlog

from fabricgym._analysis.sampling import AdaptiveSamplingStrategy, FixedIterationStrategy
from fabricgym._analysis.statistics import (
    calculate_repeatability_metrics,
    calculate_robust_metrics,
)
from fabricgym._application.exceptions import WorkloadError
from fabricgym._application.trial_artifacts import TrialContext
from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._domain.results import WorkloadMetrics
from fabricgym._domain.workload import Workload
from fabricgym._domain.workloads.progress import ProgressEvent
from fabricgym._domain.workloads.registry import (
    WorkloadDefinition,
    WorkloadRegistry,
    default_registry,
)
from fabricgym._domain.workloads.runtime import RuntimeContext
from fabricgym._infrastructure.workloads.process_log import WorkloadResult

logger = structlog.get_logger(__name__)

_ZeroArgTrial = Callable[[], "Mapping[str, float] | WorkloadResult | None"]
_ContextTrial = Callable[[TrialContext], "Mapping[str, float] | WorkloadResult | None"]

TrialCallable = _ZeroArgTrial | _ContextTrial
"""One trial: run traffic once, return metric name -> number (or None).

Or return a :class:`WorkloadResult` -- see the module docstring for when.

A callable that declares a positional parameter is handed a
:class:`~fabricgym._application.trial_artifacts.TrialContext` (repetition
index + ``save_artifact``); a zero-arg callable is called with no args.

Since: v1.0.0
"""

QUALIFIED_NAME = "fabricgym.callback"
JCT_KEY = "jct_seconds"

_POSITIONAL_KINDS = frozenset(
    {
        inspect.Parameter.POSITIONAL_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.VAR_POSITIONAL,
    }
)


class CallbackRunner:
    """WorkloadRunner that loops a user-supplied per-trial callable.

    The topology argument to :meth:`run` is intentionally unused — the
    callable drives its own traffic API; the topology exists for the
    orchestrator's telemetry and tagging phases.

    Artifacts: a callable that declares a positional parameter receives
    a :class:`TrialContext` whose ``save_artifact`` writes into a
    staging directory, and the absolute paths land in the manifest under
    ``artifact_files``.

    ``artifact_staging_dir`` chooses that directory. Left as None it is
    a fresh ``mkdtemp`` that FabricGym owns: never auto-deleted, because
    the handles on ``TrialRunResult.artifacts`` are read *after*
    ``run_trials`` returns and a context-manager temp dir would yank the
    files out from under the caller (the OS reclaims it on reboot, and
    an unused one is removed at the end of the run). Passing a directory
    instead hands that choice — and the lifetime — to the caller: it is
    created if missing, never removed, and is the seam for pointing
    artifacts at a run's results directory rather than at temp space.

    Impairments: ``on_trial_event(kind, index)`` is called with
    ``"trial_start"`` before each trial body and ``"trial_end"`` after it,
    whether it returned or raised. ``impairment_handles`` becomes
    ``TrialContext.impairments``; the runner keeps the caller's mapping
    itself rather than a copy, because the impairment session fills it in
    place only when it opens, after this runner is built.
    """

    def __init__(
        self,
        trial: TrialCallable,
        ctx: RuntimeContext | None = None,
        artifact_staging_dir: Path | None = None,
        plugin_dir: Path | None = None,
        *,
        on_trial_event: Callable[[str, int], None] | None = None,
        impairment_handles: Mapping[str, Any] | None = None,
    ) -> None:
        self._trial = trial
        self._ctx = ctx if ctx is not None else RuntimeContext()
        self._staging_dir = artifact_staging_dir
        self._plugin_dir = plugin_dir
        self._wants_ctx = _accepts_context(trial)
        self._on_trial_event = on_trial_event
        # A live view, never a copy: see the class docstring.
        self._impairment_handles: Mapping[str, Any] = (
            impairment_handles if impairment_handles is not None else {}
        )

    def run(self, workload: Workload, topology: DeployedTopology) -> WorkloadResult:
        strategy: FixedIterationStrategy | AdaptiveSamplingStrategy
        if workload.adaptive_sampling:
            strategy = AdaptiveSamplingStrategy(
                min_iter=max(AdaptiveSamplingStrategy.RFC_MINIMUM, workload.repetitions),
                max_iter=workload.max_repetitions,
                cv_threshold=workload.cv_threshold,
            )
            progress_total = workload.max_repetitions
        else:
            strategy = FixedIterationStrategy(iterations=workload.repetitions)
            progress_total = workload.repetitions

        # One staging dir and one context for the whole run, so the
        # duplicate-name check spans every repetition.
        trial_ctx: TrialContext | None = None
        staging_dir_is_ours = False
        if self._wants_ctx:
            if self._staging_dir is not None:
                self._staging_dir.mkdir(parents=True, exist_ok=True)
                artifacts_dir = self._staging_dir
            else:
                artifacts_dir = Path(tempfile.mkdtemp(prefix="fabricgym-trial-artifacts-"))
                staging_dir_is_ours = True
            trial_ctx = TrialContext(
                artifacts_dir=artifacts_dir,
                repetition=0,
                plugin_dir=self._plugin_dir,
                impairments=self._impairment_handles,
            )

        samples: dict[str, list[float]] = {}
        jct_samples: list[float] = []
        engine_result: WorkloadResult | None = None
        trial_windows: list[dict[str, Any]] = []
        while True:
            decision = strategy.should_continue(jct_samples)
            if not decision["continue"]:
                break
            index = len(jct_samples)
            window_start = datetime.now(UTC)
            if self._on_trial_event is not None:
                self._on_trial_event("trial_start", index)
            started = time.monotonic()
            try:
                if trial_ctx is not None:
                    trial_ctx.repetition = index
                    returned = cast("_ContextTrial", self._trial)(trial_ctx)
                else:
                    returned = cast("_ZeroArgTrial", self._trial)()
                # Before trial_end: restoring an impairment released there is
                # not the trial's time.
                elapsed = time.monotonic() - started
                window_end = datetime.now(UTC)
            except Exception as exc:
                if trial_ctx is not None:
                    # The run dies here, so the manifest never records
                    # where the artifacts went — say it in the log.
                    logger.error(
                        "callback_trial_failed_artifacts_retained",
                        trial=index,
                        artifacts_dir=str(trial_ctx.artifacts_dir),
                        saved=sorted(trial_ctx.handles),
                    )
                raise WorkloadError(
                    f"callback trial {index} raised {type(exc).__name__}: {exc}"
                ) from exc
            finally:
                if self._on_trial_event is not None:
                    self._on_trial_event("trial_end", index)
            trial_windows.append(
                {
                    "trial": index,
                    "start": window_start.isoformat(),
                    "end": window_end.isoformat(),
                }
            )

            if isinstance(returned, WorkloadResult):
                if workload.adaptive_sampling or workload.repetitions != 1:
                    raise WorkloadError(
                        f"callback trial {index} returned a WorkloadResult, which must be "
                        "the run's only repetition: pass repetitions=1 and no "
                        "adaptive_sampling, or return a metric mapping instead"
                    )
                engine_result = returned
                returned = _headline_metrics(returned.metrics)
            trial_metrics = _validate_trial_metrics(returned, index, elapsed)
            for key, value in trial_metrics.items():
                samples.setdefault(key, []).append(value)
            jct_samples.append(trial_metrics[JCT_KEY])

            self._ctx.progress(
                ProgressEvent.of(("trial", min(index + 1, progress_total), progress_total))
            )
            logger.info("callback_trial_completed", trial=index, jct_seconds=trial_metrics[JCT_KEY])

        if "warning" in decision:
            logger.warning("callback_sampling_warning", warning=decision["warning"])

        stats = {key: _stats_block(values) for key, values in samples.items()}
        metrics = (
            engine_result.metrics
            if engine_result is not None
            else WorkloadMetrics(jct_seconds=fmean(jct_samples), fct_samples=jct_samples)
        )
        engine_artifacts = engine_result.manifest_artifacts if engine_result is not None else {}
        engine_plugins = dict(engine_artifacts.get("plugins") or {})
        if QUALIFIED_NAME in engine_plugins:
            raise WorkloadError(
                f"callback trial returned a plugins block under {QUALIFIED_NAME!r}, "
                "which is the callback runner's own namespace"
            )
        return WorkloadResult(
            metrics=metrics,
            process_logs=engine_result.process_logs if engine_result is not None else [],
            metrics_dataframe=(
                engine_result.metrics_dataframe if engine_result is not None else None
            ),
            manifest_artifacts={
                **engine_artifacts,
                "plugins": {
                    **engine_plugins,
                    QUALIFIED_NAME: {
                        "trial_stats": stats,
                        "trial_samples": {k: list(v) for k, v in samples.items()},
                        "trial_windows": trial_windows,
                        "stop_reason": decision["reason"],
                        "trials": len(jct_samples),
                        "artifact_files": _artifact_files(trial_ctx, staging_dir_is_ours),
                    },
                },
            },
        )


def _accepts_context(trial: TrialCallable) -> bool:
    """Whether ``trial`` should be called with a :class:`TrialContext`.

    Yes when the callable can take the context positionally. Keyword-only
    parameters and ``**kwargs`` don't count — ``lambda *, verbose=False``
    is a zero-arg trial with a knob, not a context-taking one, and
    calling it positionally would raise a TypeError misattributed to the
    trial body. A callable whose signature cannot be introspected (some
    C builtins) is likewise called with no arguments, as it was before
    the context existed.
    """
    try:
        parameters = inspect.signature(trial).parameters.values()
    except (TypeError, ValueError):
        logger.warning("callback_signature_uninspectable", trial=repr(trial))
        return False
    return any(param.kind in _POSITIONAL_KINDS for param in parameters)


def _artifact_files(trial_ctx: TrialContext | None, staging_dir_is_ours: bool) -> dict[str, str]:
    """Manifest view of the saved artifacts: name -> absolute path str.

    Plain ``str`` on purpose — ``Path`` (and numpy scalars) are not
    JSON-serializable and would break the manifest save.
    """
    if trial_ctx is None:
        return {}
    files = {name: str(handle.path) for name, handle in trial_ctx.handles.items()}
    if not files and staging_dir_is_ours:
        # Nothing saved in a dir we made: drop it instead of littering
        # temp space. A caller-supplied dir is the caller's to remove.
        with contextlib.suppress(OSError):
            trial_ctx.artifacts_dir.rmdir()
    return files


def _headline_metrics(metrics: WorkloadMetrics) -> dict[str, float]:
    """The scalars a WorkloadResult trial contributes to the trial statistics."""
    headline = {JCT_KEY: metrics.jct_seconds}
    if metrics.throughput_gbps is not None:
        headline["throughput_gbps"] = metrics.throughput_gbps
    return headline


def _validate_trial_metrics(returned: object, index: int, elapsed: float) -> dict[str, float]:
    """Normalize one trial's return value; fail loudly on contract breaches."""
    if returned is None:
        returned = {}
    if not isinstance(returned, Mapping):
        raise WorkloadError(
            f"callback trial {index} returned {type(returned).__name__}; expected a "
            "mapping of metric name -> number (or None)"
        )
    metrics: dict[str, float] = {}
    for key, value in returned.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise WorkloadError(
                f"callback trial {index} metric '{key}' is {type(value).__name__}; "
                "metric values must be numbers"
            )
        metrics[str(key)] = float(value)
    jct = metrics.get(JCT_KEY, elapsed)
    if jct <= 0:
        raise WorkloadError(
            f"callback trial {index} reported jct_seconds={jct}; must be > 0 "
            "(omit the key to use wall-clock time)"
        )
    metrics[JCT_KEY] = jct
    return metrics


def _stats_block(values: list[float]) -> dict[str, Any]:
    """CV/CI + robust/outlier statistics for one metric's samples.

    Key set must stay in lockstep with ``trials.TrialStats`` — the façade
    constructs ``TrialStats(**block)``. (The robust block's mean/std are
    the same values the repeatability block computes; the update is a
    no-op for those keys.)
    """
    block = calculate_repeatability_metrics(values)
    block.update(calculate_robust_metrics(values))
    block["n"] = len(values)
    block["minimum"] = min(values)
    block["maximum"] = max(values)
    return block


def _cli_factory(_ctx: RuntimeContext) -> CallbackRunner:
    raise WorkloadError(
        "the callback workload cannot be launched from the CLI; construct it "
        "programmatically via fabricgym._application.trials.run_trials()"
    )


definition = WorkloadDefinition(
    vendor="fabricgym",
    name="callback",
    description="User-supplied per-trial callable under FabricGym's trial loop",
    provides=[],
    params=[],
    runner_factory=_cli_factory,
    requires_topology=True,
    min_endpoints=0,
    is_lossless=False,
    requires_l3_addressing=False,
)


def register_callback_definition(registry: WorkloadRegistry | None = None) -> None:
    """Idempotently register the callback workload definition.

    Registration makes ``Workload(kind="fabricgym.callback")`` resolvable
    (``min_endpoints_required``, ``is_lossless``, orchestrator artifact
    promotion). No pyproject entry point on purpose — see module docstring.
    """
    reg = registry if registry is not None else default_registry
    try:
        reg.get(QUALIFIED_NAME)
    except (KeyError, ValueError):
        reg.register(definition)
