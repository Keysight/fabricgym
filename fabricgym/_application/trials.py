"""run_trials() — the public façade for callback-workload runs.

The sonic-mgmt integration's single test-author surface (architecture
doc, Traffic generation): a test keeps its traffic code and hands
FabricGym a per-trial callable (no arguments, or one ``TrialContext``);
FabricGym supplies the trial loop, adaptive sampling, per-metric
statistics, and artifacts. Engine
choice (a vendor traffic engine, OTG, anything else) lives inside the callable
and never leaks into this surface.

The callable goes through the real ``RunOrchestrator`` — not a
bare loop — so telemetry gating, artifact promotion, storage, and
manifest writing behave exactly as they do for every other workload.

Results storage is opt-in, and the default throws results away
=============================================================

``run_trials`` keeps everything in memory unless you hand it a
repository. Nothing reaches disk, no run directory exists, and
``ctx.save_artifact()`` writes into temp space — so ``fabricgym
results`` shows nothing afterwards and a container takes the artifacts
with it when it exits. That is the right mode for a throwaway probe and
the wrong one for anything whose numbers someone will look for later,
and the two read identically at the call site, so the in-memory case
logs a warning naming the fix.

    from fabricgym.trials import FileSystemRepository

    trials.run(trial, topology=t)                            # discarded
    trials.run(trial, topology=t, storage=FileSystemRepository())
    trials.run(trial, topology=t,
               storage=FileSystemRepository(results_root=Path("/srv/results")))

The second form lands in the standard results tree (``runs/`` in
``FABRICGYM_RESULTS_ROOT``, else in the installation's results root), so
API and CLI runs interleave as one sequence with nothing extra to pass.
The third names the results root (runs go in its ``runs/``, reports and
the other results files beside them); give it an **absolute** path, since
a relative one is resolved against the process working directory each
time it is used.

Either filesystem form also buys the CLI's run-directory handling: the
directory is claimed before the workload starts, ``save_artifact`` and
``ctx.plugin_dir`` write inside it, and a run that dies before
committing a manifest is removed if empty or moved to the debug root if
it has content.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Iterator, Union

import structlog

from fabricgym._application.orchestrator import (
    ResultsRepository,
    RunOrchestrator,
    TelemetryManager,
)
from fabricgym._application.trial_artifacts import ArtifactHandle
from fabricgym._domain.fabric.credentials import CredentialStore
from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._domain.results import RunResults
from fabricgym._domain.run import RUN_ID_FORMAT, Run
from fabricgym._domain.telemetry import TelemetryConfig
from fabricgym._domain.workload import Workload
from fabricgym._domain.workloads.runtime import RuntimeContext, ignore_cancel_hook
from fabricgym._infrastructure.plugin_pins import verify_plugin_namespaces
from fabricgym._infrastructure.workloads.callback import (
    QUALIFIED_NAME,
    CallbackRunner,
    TrialCallable,
    register_callback_definition,
)

if TYPE_CHECKING:
    from fabricgym._application.impairments.session import ImpairmentSession
    from fabricgym._config.settings import OtelSettings
    from fabricgym._domain.impairments.spec import ImpairmentSpec
    from fabricgym._domain.otel import OtelRun

logger = structlog.get_logger(__name__)


@contextmanager
def _collector_marked(telemetry_manager: Any, marker: Path) -> Iterator[None]:
    """Label the manager's collector with this run's in-progress marker, for the run.

    Another installation reclaims a collector whose run has ended, so a
    collector a hard-killed run left behind does not hold the host's slot.
    `fabricgym run` passes the marker when it builds the manager; a manager
    built elsewhere (`fabricgym experiment step`, an embedder) has none, and
    gets this run's here. Only then: a marker the caller set stays, and the
    marker is taken off again after the run, so a manager reused for the next
    run gets that run's. A telemetry session exposes no collector, since its
    collector outlives the run.
    """
    collector = getattr(telemetry_manager, "collector", None)
    if (
        collector is None
        or not hasattr(collector, "run_marker")
        or collector.run_marker is not None
    ):
        yield
        return
    collector.run_marker = marker
    try:
        yield
    finally:
        collector.run_marker = None


def _prune_empty(directories: Iterable[Path]) -> None:
    """Remove run-directory subdirectories we created that stayed empty.

    The ``plugins/`` parent goes too once its last child does — it exists
    only to hold them.
    """
    for directory in directories:
        _rmdir_if_empty(directory)
        if directory.parent.name == "plugins":
            _rmdir_if_empty(directory.parent)


def _rmdir_if_empty(directory: Path) -> None:
    if directory.exists() and not any(directory.iterdir()):
        directory.rmdir()


@dataclass(frozen=True)
class TrialStats:
    """Repeatability + robust statistics for one metric across trials.

    Field names exactly match the ``_stats_block`` keys emitted by
    ``CallbackRunner`` (this class is constructed as ``TrialStats(**block)``).

    Since: v1.0.0
    """

    n: int
    """Number of trials that reported this metric."""
    mean: float
    """Arithmetic mean of the samples, in the metric's own unit."""
    std: float
    """Sample standard deviation (ddof=1); 0.0 for a single sample."""
    cv_pct: float
    """Coefficient of variation, ``std / mean`` in percent. 0.0 for a single
    sample; infinite when the mean is zero or negative."""
    ci_95_lower: float
    """Lower bound of the 95% confidence interval for the mean (Student's
    t); equals ``mean`` for a single sample."""
    ci_95_upper: float
    """Upper bound of the 95% confidence interval for the mean (Student's
    t); equals ``mean`` for a single sample."""
    minimum: float
    """Smallest sample."""
    maximum: float
    """Largest sample."""
    median: float
    """Median of the samples."""
    mad: float
    """Median absolute deviation, scaled by 1.4826 so it estimates ``std``
    for normally distributed data."""
    outlier_count: int
    """Samples outside the Tukey fences (1.5 x IQR beyond the quartiles).
    Always 0 below four samples, where no fence is computed."""
    outlier_pct: float
    """``outlier_count`` as a percentage of ``n``."""
    data_quality: str
    """``"OK"``, or ``"WARN"`` when ``outlier_pct`` exceeds 20."""
    passes_repeatability: bool
    """Whether ``cv_pct`` is below 10. Independent of the run's own
    ``cv_threshold``; always True for a single sample."""


@dataclass(frozen=True)
class TrialRunResult:
    """What ``run_trials`` returns.

    ``stats``/``samples`` are also persisted in the manifest under
    ``results.artifacts["plugins"]["fabricgym.callback"]`` so assertions
    and post-hoc analysis read the same numbers.

    ``artifacts`` holds whatever the callable saved via
    ``ctx.save_artifact()``, keyed by name. The files live in the run's
    own ``artifacts/`` directory when storage preallocated one, and
    otherwise in a staging directory that outlives the run (see
    ``CallbackRunner``).

    Since: v1.0.0
    """

    results: RunResults
    """The run's full results, as stored: ``metrics.jct_seconds`` is the
    mean ``jct_seconds`` across trials (or a trial-returned
    ``WorkloadResult``'s own metrics), and the manifest blocks sit under
    ``artifacts["plugins"]``."""
    stats: dict[str, TrialStats]
    """Per-metric statistics across trials, keyed by the metric names the
    trial returned. Always has ``jct_seconds``."""
    samples: dict[str, list[float]]
    """Raw per-trial values per metric, in trial order; same keys as
    ``stats``."""
    artifacts: dict[str, ArtifactHandle] = field(default_factory=dict)
    """Files the trials saved or attached, by artifact name. Empty when the
    trial callable takes no context."""
    impairments: list[dict[str, Any]] = field(default_factory=list)
    """Per-firing impairment records (also in ``impairments.json`` when stored)."""


def _otel_collection_cls():  # indirection for tests
    from fabricgym._infrastructure.telemetry.otel import OtelCollection

    return OtelCollection


def run_trials(
    trial: TrialCallable,
    *,
    topology: DeployedTopology,
    name: str = "callback-trials",
    repetitions: int = 5,
    adaptive_sampling: bool = False,
    cv_threshold: float = 10.0,
    max_repetitions: int = 50,
    telemetry: TelemetryConfig | None = None,
    telemetry_manager: TelemetryManager | None = None,
    otel: bool = False,
    credential_store: CredentialStore | None = None,
    storage: ResultsRepository | None = None,
    tags: dict[str, Union[str, int, float, bool]] | None = None,
    workload_params: dict[str, Any] | None = None,
    artifact_staging_dir: Path | None = None,
    run_id: str | None = None,
    impairments: list[ImpairmentSpec] | None = None,
    lab_dir: Path | None = None,
    ignore_dangling_impairments: bool = False,
    settings: OtelSettings | None = None,
    ledger_dir: Path | None = None,
) -> TrialRunResult:
    """Run ``trial`` repeatedly under FabricGym's trial loop.

    The entry point for a test that already drives its own traffic: the
    test keeps its traffic code and passes one trial as a callable, and
    FabricGym repeats it (a fixed count, or until the ``jct_seconds`` CV
    settles), computes per-metric statistics, runs telemetry and
    impairments around it, and stores the run like any CLI run. Reach for
    it rather than a workload plugin when the traffic setup belongs to the
    test, not to a reusable engine. Exported as ``fabricgym.trials.run``.

    Every metric a trial returns must be a number, and every trial should
    return the same keys; ``jct_seconds`` is the one FabricGym reads
    itself. A trial may instead return a ``WorkloadResult`` from an engine
    that reports in FabricGym's results format, but only on a run of one
    fixed repetition.

    Pass ``storage``: the default keeps nothing (see below).

    Example:
        A trial that times a transfer, keeps a per-trial capture, and is
        stored in the standard results tree:

        ```python {.illustrative}
        from fabricgym import trials
        from fabricgym.trials import FileSystemRepository, TrialContext

        def one_trial(ctx: TrialContext) -> dict[str, float]:
            gbps, seconds, capture = send_traffic()  # the test's own code
            ctx.save_artifact(f"capture-rep{ctx.repetition}", capture)
            return {"jct_seconds": seconds, "throughput_gbps": gbps}

        result = trials.run(
            one_trial,
            topology=deployed,  # a DeployedTopology the test already holds
            repetitions=10,
            storage=FileSystemRepository(),
        )
        assert result.stats["throughput_gbps"].mean > 90.0
        assert result.stats["jct_seconds"].passes_repeatability
        ```

    Args:
        trial: Callable running one trial; returns a flat mapping of
            metric name -> number (or None). ``jct_seconds`` is
            reserved: it drives adaptive-sampling convergence, and
            wall-clock time is substituted when the key is absent.
            Declare one parameter to receive a ``TrialContext``
            (``ctx.repetition``, ``ctx.save_artifact(name, data)``);
            zero-arg callables are called with no arguments.
        topology: The deployed topology (used by telemetry and tagging;
            the callable addresses its own endpoints).
        name: Run name landing in ``results.run_name``.
        repetitions: Trial count (fixed mode) or adaptive minimum.
        adaptive_sampling: Stop early once jct CV < ``cv_threshold``.
        cv_threshold: CV percentage for the adaptive stop condition.
        max_repetitions: Adaptive-mode ceiling.
        telemetry: TelemetryConfig for the run. Telemetry runs only when
            both this and ``telemetry_manager`` are given; both default to
            None, which leaves it off.
        telemetry_manager: The telemetry manager that starts and checks
            collection, for example an open
            [`TelemetrySession`][fabricgym.telemetry.TelemetrySession]
            (managed or attached).
        otel: Start a per-run OTLP collector
            (https://keysight.github.io/fabricgym/contributing/design/otel-collection.html) and expose it as ``RuntimeContext.otel``. Needs storage that opens
            a run scope; otherwise raises ValueError.
        credential_store: Forwarded to the runner context and telemetry.
        storage: Where results go. **None (the default) discards them**
            — in memory only, no run directory, no manifest, artifacts
            in temp space, invisible to ``fabricgym results``; this case
            logs a warning. Pass ``FileSystemRepository()`` for the
            standard results tree, so the run interleaves with CLI runs,
            or ``FileSystemRepository(results_root=...)`` for a tree of your
            own — absolute, since a relative path resolves against the
            working directory at use time. Either filesystem form also
            gets the CLI's run-directory handling: artifacts and
            ``ctx.plugin_dir`` land inside the run directory, and a run
            that fails before writing a manifest is removed if empty or
            moved to the debug root if it has content. See the module
            docstring.
        tags: User tags merged over auto-extracted topology tags.
        workload_params: Recorded verbatim in the manifest.
        artifact_staging_dir: Where ``ctx.save_artifact()`` writes.
            None (default) uses the run's own ``artifacts/`` directory
            when storage can preallocate one, and otherwise a fresh temp
            directory that outlives the run; pass a directory to own the
            files' location and lifetime yourself.
        run_id: Names the run and its directory. None (default)
            generates one in the CLI's format from the current time, so
            API and CLI runs interleave as a single sequence in the
            results tree with nothing extra to pass.
        impairments: Declared fabric changes for this run; see
            ``fabricgym.impairments``. A declaration without a trigger is
            manual: the trial fires it with ``ctx.impairments[name].inject()``
            and ``.restore()``, so it needs a trial that takes a context.
            Anything still applied is restored when the run ends, however it
            ends.
        lab_dir: Lab repo root this run writes its impairment ledger to,
            or the workspace root for a fabric from the library. Needed only
            when several ``lab_dirs`` are configured; otherwise the only lab
            (or, with none, the library) is used. Any other path raises
            ``LabDirError``. Every run first checks
            the fabric's ledger in every configured hierarchy (the library
            and each lab), with or without impairments of its own.
        ignore_dangling_impairments: Run even though an earlier run left
            impairments applied on this fabric, recording what was ignored
            in the manifest and its warnings. Without it such a run raises
            ``DanglingImpairments``.
        settings: The collector settings ``otel=True`` uses. Without it they
            come from the installation's settings, which raises
            ``NoInstallationError`` when there is none; an embedding program
            with no installation passes them here.
        ledger_dir: Directory this run keeps its impairment ledger in: the
            ledger is ``<ledger_dir>/impairments/<fabric name>.yaml``. When
            given, it is the only ledger the run writes and the only one the
            dangling-entry preflight reads, ``lab_dir`` is ignored, and no
            installation is looked for. Without it the ledger locations come
            from the installation's fabric paths, which raises
            ``NoInstallationError`` when there is none.

    Returns:
        TrialRunResult with the full RunResults, per-metric
        TrialStats, raw per-trial samples, handles for any artifacts
        the callable saved, and the per-firing impairment records.

    Raises:
        ValidationError: If the run fails pre-run validation.
        WorkloadError: If a trial raises or breaches the metric contract.
        NoInstallationError: If ``otel=True`` without ``settings``, or the run
            has no ``ledger_dir``, and there is no installation.
        DanglingImpairments: If this fabric's ledger, in any configured
            hierarchy, holds impairments an earlier run left applied (see
            ``ignore_dangling_impairments``).
        ImpairmentValidationError: If a declaration or its targets fail
            validation; nothing on the fabric has changed.
        ImpairmentError: If an impairment action fails on a run whose
            trials succeeded. A failing trial stays the run's error.
        PluginNamespaceChanged: If an installed plugin package's namespace
            differs from the one recorded when it was first seen (checked
            before any work; ``fabricgym plugins accept`` accepts it).
        PinRecordError: If the plugin namespace record is unreadable.

    Since: v1.0.0
    """
    verify_plugin_namespaces()
    register_callback_definition()
    if storage is None:
        # Deliberately not suppressed under pytest. An embedding suite is
        # pytest too, and that is exactly where a run whose results nobody
        # can find later is worth flagging.
        logger.warning(
            "trials_run_results_discarded",
            hint=(
                "storage=None keeps this run in memory: no run directory, no "
                "manifest, and ctx.save_artifact() writes to temp space that "
                "'fabricgym results' will never show. Pass "
                "storage=FileSystemRepository() to persist into the standard "
                "results tree alongside CLI runs, or "
                "FileSystemRepository(results_root=<absolute path>) for your own."
            ),
        )
    workload = Workload(
        kind=QUALIFIED_NAME,
        message_sizes_mb=[1.0],  # required by the model; inert for callback trials
        repetitions=repetitions,
        adaptive_sampling=adaptive_sampling,
        cv_threshold=cv_threshold,
        max_repetitions=max_repetitions,
    )

    # Claim the run directory before the workload starts, exactly as the CLI
    # does, so an embedder gets the same deal without asking: artifacts and
    # plugin-private files land inside the run directory instead of temp
    # space, and a run that dies before committing a manifest is removed (if
    # empty) or moved to the debug root (if it has content). A repository
    # that can't preallocate — the in-memory default — declines and
    # everything falls back to the previous temp-space behavior.
    resolved_run_id = run_id or datetime.now().astimezone().strftime(RUN_ID_FORMAT)
    open_scope = getattr(storage, "run_scope", None)
    scope = open_scope(resolved_run_id) if open_scope is not None else None
    if otel and scope is None:
        raise ValueError(
            "run_trials(otel=True) needs storage with a run scope, e.g. "
            "FileSystemRepository(): the collector writes into the run directory"
        )

    with ExitStack() as stack:
        run_dir = stack.enter_context(scope).run_dir if scope is not None else None
        if scope is not None:
            stack.enter_context(_collector_marked(telemetry_manager, scope.marker_path))
        if run_dir is not None:
            # The scope may have advanced past a second that was already
            # taken, so the granted id — not the requested one — is what
            # must name this run everywhere downstream.
            resolved_run_id = run_dir.name

        # Built before any mkdir, as the CLI does: a config error (bad sink,
        # missing credential) then leaves the scope empty, so it is removed
        # rather than filed under the debug root.
        otel_collection = None
        if otel:
            # scope is not None here (checked above), so run_dir is set.
            assert run_dir is not None
            from fabricgym._config.settings import get_settings

            otel_settings = settings if settings is not None else get_settings().telemetry.otel
            otel_collection = _otel_collection_cls()(
                run_dir=run_dir,
                run_id=resolved_run_id,
                settings=otel_settings,
                credential_store=credential_store,
            )

        # Also before any mkdir, and only once the run id is final (the ledger
        # names its owner by it): a refusal leaves the scope empty, so removed.
        session = _impairment_session(
            impairments,
            topology=topology,
            lab_dir=lab_dir,
            ledger_dir=ledger_dir,
            run_id=resolved_run_id,
            credential_store=credential_store,
            ignore_dangling=ignore_dangling_impairments,
            otel=otel_collection,  # its firings go out as spans; None when collection is off
        )
        session.set_run_dir(run_dir)  # None without storage: nothing is written
        # A run with nothing declared and nothing ignored records nothing, so it
        # stays exactly what it was before impairments existed.
        active = session.active

        staging_dir = artifact_staging_dir
        plugin_dir: Path | None = None
        ours: list[Path] = []
        if run_dir is not None:
            # An explicitly-passed staging dir stays the caller's, in
            # location and in lifetime; we neither adopt nor prune it.
            if staging_dir is None:
                staging_dir = run_dir / "artifacts"
                ours.append(staging_dir)
            plugin_dir = run_dir / "plugins" / QUALIFIED_NAME
            ours.append(plugin_dir)
            for directory in ours:
                directory.mkdir(parents=True, exist_ok=True)

        run = Run(
            # Must match the claimed directory: save() only re-uses an
            # existing run dir when it recognizes it as this run's, so a
            # drifting id would allocate a second directory and strand
            # every artifact in the first.
            id=resolved_run_id,
            name=name,
            topology=topology,
            workload=workload,
            telemetry=telemetry,
            tags=tags or {},
            workload_params=workload_params or {},
        )
        runner = CallbackRunner(
            trial,
            ctx=RuntimeContext(
                credential_store=credential_store,
                artifacts_dir=staging_dir,
                plugin_dir=plugin_dir,
                otel=otel_collection,
                run_id=resolved_run_id,
                on_cancel=session.add_cancel_hook if active else ignore_cancel_hook,
            ),
            artifact_staging_dir=staging_dir,
            plugin_dir=plugin_dir,
            on_trial_event=session.events.publish_lifecycle if active else None,
            # The session's own dict, which open() fills in place.
            impairment_handles=session.handles,
        )
        orchestrator = RunOrchestrator(
            workload_runner=runner,
            telemetry=telemetry_manager,
            storage=storage,
            credential_store=credential_store,
            otel=otel_collection,
            impairments=session if active else None,
        )
        try:
            results = orchestrator.execute(run)
        finally:
            # Before the scope exits, always: a directory we created and
            # nobody wrote to must not count as content, or a failed run
            # would be filed for triage instead of cleanly removed.
            _prune_empty(ours)

    block = results.artifacts.get("plugins", {}).get(QUALIFIED_NAME, {})
    stats = {key: TrialStats(**values) for key, values in block.get("trial_stats", {}).items()}
    samples = {key: list(values) for key, values in block.get("trial_samples", {}).items()}
    artifacts = {
        artifact_name: ArtifactHandle(name=artifact_name, path=Path(path))
        for artifact_name, path in block.get("artifact_files", {}).items()
    }
    return TrialRunResult(
        results=results,
        stats=stats,
        samples=samples,
        artifacts=artifacts,
        impairments=session.records(),
    )


def _impairment_session(
    impairments: list[ImpairmentSpec] | None,
    *,
    topology: DeployedTopology,
    lab_dir: Path | None,
    ledger_dir: Path | None,
    run_id: str,
    credential_store: CredentialStore | None,
    ignore_dangling: bool,
    otel: OtelRun | None,
) -> ImpairmentSession:
    """Build this run's impairment session and refuse the run if it can't proceed.

    Preflight runs whether or not anything is declared: a dangling ledger
    entry blocks every run on the fabric.
    """
    from fabricgym._application.impairments.ledger import Ledger
    from fabricgym._application.impairments.recovery import fabric_ledgers
    from fabricgym._application.impairments.session import ImpairmentSession
    from fabricgym._config.fabric_paths import load_fabric_paths

    if ledger_dir is not None:
        # Explicit location: nothing to discover, so no installation is needed.
        ledger = Ledger(ledger_dir, topology.name)
        preflight_ledgers = [ledger]
    else:
        paths = load_fabric_paths()
        target = paths.write_target_without_input(lab_dir)
        ledger = Ledger(target.fabric_dir, topology.name)
        # Preflight reads the fabric's ledger in every hierarchy: the CLI may
        # have ledgered this fabric somewhere other than this write target.
        preflight_ledgers = fabric_ledgers(paths, topology.name)
    session = ImpairmentSession(
        list(impairments or []),
        topology=topology,
        ledger=ledger,
        preflight_ledgers=preflight_ledgers,
        run_id=run_id,
        event_fidelity={},
        callback_run=True,
        credential_store=credential_store,
        ignore_dangling=ignore_dangling,
        otel=otel,
    )
    session.preflight()
    session.validate()
    session.check_targets()
    return session
