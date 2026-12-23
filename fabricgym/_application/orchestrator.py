"""
Run orchestrator - Main application service.

Replaces the old Ansible playbook with clean Python orchestration.
"""

from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional, Protocol

import structlog

from fabricgym._application import telemetry_gate
from fabricgym._application.exceptions import ValidationError
from fabricgym._application.impairments.manager import ImpairmentError
from fabricgym._application.run_manifest import _run_namespaces as _run_namespaces
from fabricgym._application.run_manifest import apply_workload_output
from fabricgym._application.telemetry_gate import StartedSource, TelemetryVerdict
from fabricgym._domain.results import RunResults
from fabricgym._domain.run import Run, RunStatus, descriptive_name
from fabricgym._domain.telemetry_sources import health_metrics
from fabricgym._infrastructure.workloads.process_log import WorkloadResult
from fabricgym._infrastructure.workloads.protocols import WorkloadRunner

if TYPE_CHECKING:
    import pandas as pd
    from rich.console import Console

    from fabricgym._application.impairments.session import ImpairmentSession
    from fabricgym._application.progress import ProgressBroker
    from fabricgym._application.telemetry_sources import (
        TelemetrySource,
        WorkloadTelemetrySource,
    )
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.otel import OtelReport
    from fabricgym._domain.telemetry_expectations import Expectations

logger = structlog.get_logger(__name__)


def _save_metrics_dataframe(
    frame: "pd.DataFrame", run_dir: Path, artifacts: dict[str, Any]
) -> None:
    """Write a workload's raw metrics frame as metrics.parquet.

    Failing to save is logged, not raised: the run's own results stand.
    """
    try:
        parquet_path = run_dir / "metrics.parquet"
        # Convert categorical columns to strings for parquet compatibility
        # (mixed-type categoricals like series can have ints and strings)
        for col in frame.select_dtypes(include=["category"]).columns:
            frame[col] = frame[col].astype(str)
        frame.to_parquet(parquet_path, index=False)
    except Exception as e:
        logger.warning("metrics_dataframe_save_failed", error=str(e))
        return
    artifacts["metrics_dataframe"] = "metrics.parquet"
    logger.info(
        "metrics_dataframe_saved",
        path=str(parquet_path),
        rows=len(frame),
        metrics=frame["metric"].nunique() if "metric" in frame.columns else None,
    )


class OtelLifecycle(Protocol):
    """Per-run OTLP collector, as the orchestrator drives it."""

    def start(self) -> None: ...

    def stop(self) -> "OtelReport": ...

    def abort(self) -> None: ...


class TelemetryManager(Protocol):
    """Protocol for telemetry stack management."""

    def ensure_running(self, fresh_start: bool = False) -> bool:
        """Ensure telemetry stack is running. Returns True if started."""
        ...

    def node_sources(
        self,
        names: Iterable[str],
        credential_store: "CredentialStore | None" = None,
    ) -> "list[TelemetrySource]":
        """The node sources ``names`` asks for, ready to start; raises
        TelemetryRefused naming any source this manager cannot serve."""
        ...


class RunDirScope(Protocol):
    """A claimed run directory whose lifetime is tied to a context manager.

    Structural on purpose: the concrete implementation lives in
    ``fabricgym._results``, which the application layer must not import.
    """

    run_dir: Path

    def __enter__(self) -> "RunDirScope": ...

    def __exit__(self, *exc: object) -> None: ...


class ResultsRepository:
    """Minimal results repository interface for orchestrator."""

    def save(self, results: RunResults) -> Optional[Path]:
        """Save results. Returns path to saved results if applicable."""
        pass

    def run_scope(self, run_id: str) -> Optional[RunDirScope]:
        """Claim this run's directory *before* the run starts, if possible.

        Optional capability. A repository that returns None (the default,
        and the only sensible answer for an in-memory one) simply gets no
        preallocation: callers fall back to temporary space and nothing
        else changes.

        Implementing it buys the caller the CLI's whole run-directory
        deal — artifacts and plugin-private files land inside the run
        directory rather than temp space, and a run that dies before
        committing a manifest is cleaned up or routed for triage rather
        than left behind. Callers probe with ``getattr`` rather than
        isinstance, so third-party repositories are unaffected.
        """
        return None


class RunOrchestrator:
    """
    Main run orchestrator - replaces Ansible playbook logic.

    Coordinates:
    - Telemetry startup
    - Workload execution
    - Results collection

    Topology deployment happens upstream in the CLI layer (run_execution.py).

    Example:
        >>> orchestrator = RunOrchestrator(
        ...     workload_runner=TrafficRunner(),
        ...     telemetry=telemetry_manager,
        ...     storage=filesystem_repo
        ... )
        >>> result = orchestrator.execute(run)
    """

    def __init__(
        self,
        workload_runner: WorkloadRunner,
        telemetry: Optional[TelemetryManager] = None,
        storage: Optional[ResultsRepository] = None,
        id_allocator: Optional[Callable[[], int]] = None,
        credential_store: "Optional[CredentialStore]" = None,
        progress_broker: "Optional[ProgressBroker]" = None,
        otel: "Optional[OtelLifecycle]" = None,
        impairments: "Optional[ImpairmentSession]" = None,
    ):
        """
        Initialize orchestrator with dependencies.

        Args:
            workload_runner: Workload execution implementation
            telemetry: Telemetry manager (optional)
            storage: Results storage (optional)
            id_allocator: Callable returning the next stable result_id.
                Defaults to ``ResultManager().get_next_id`` when *storage*
                is provided, or a monotonic counter starting at 1 when it
                isn't. Injecting directly lets tests avoid importing
                `fabricgym._results`.
            credential_store: Fabric credential store, forwarded to
                ``TelemetryManager.node_sources`` so a source can resolve
                the mTLS material nodes' ``gnmi`` blocks name.
            progress_broker: Optional progress broker for emitting run
                start/end lifecycle events to the progress subsystem.
            otel: Per-run OTLP collector; started before the workload,
                stopped after it, aborted on any workload exception.
            impairments: Opened right before the workload. Closed at the end of
                the run's ``try`` on success (a close error fails the run) and
                in its ``except`` on failure (a close error is logged, and the
                workload's error stays the outcome); either way before the OTLP
                collector's ``stop()`` or ``abort()``. Its records land in
                ``impairments.json`` and the manifest's ``impairments`` block.
        """
        self.workload_runner = workload_runner
        self.telemetry = telemetry
        self.storage = storage
        self._id_allocator = id_allocator
        self._credential_store = credential_store
        self._progress_broker = progress_broker
        self._otel = otel
        self._impairments = impairments

        logger.info("orchestrator_initialized")

    def _allocate_result_id(self) -> int:
        """Return the next stable result_id, using the injected allocator
        if set. Falls back to ``ResultManager().get_next_id`` when storage
        is configured, or a monotonic counter otherwise."""
        if self._id_allocator is not None:
            return self._id_allocator()
        if self.storage is not None:
            from fabricgym._results import ResultManager

            # The storage's own tree when it has one (FileSystemRepository), so an
            # explicit results_root needs no installation to resolve the default root.
            manager = getattr(self.storage, "manager", None)
            if manager is None:
                manager = ResultManager()
            return int(manager.get_next_id())
        # Storage-less fallback: monotonic counter avoids always-1 collisions.
        if not hasattr(self, "_fallback_id_counter"):
            self._fallback_id_counter = 0
        self._fallback_id_counter += 1
        return self._fallback_id_counter

    def _extract_topology_tags(self, run: Run) -> dict:
        """
        Auto-extract topology metadata as tags.

        Extracts:
        - fabric (str): the topology's name, whole (e.g. "link-failure-clos")
        - hosts (int): count of host nodes, when there are any
        - topology_type (str): the topology's platform, e.g. "containerlab"

        A user's tag of the same key overrides these.
        """
        tags: dict[str, Any] = {"fabric": run.topology.name}
        hosts = len(run.topology.hosts())
        if hosts:
            tags["hosts"] = hosts
        tags["topology_type"] = run.topology.platform
        return tags

    @staticmethod
    def _name_from_swept_sizes(run: Run, metrics: Any) -> None:
        """Append the swept sizes to a run that asked for them (``name_sizes_from_results``).

        The ``descriptive_name`` tag follows only when it still equals the
        name, i.e. when the CLI set it rather than the user.
        """
        if not run.name_sizes_from_results:
            return
        swept = [
            float(r["message_size_mb"])
            for r in (getattr(metrics, "sweep_results", None) or [])
            if isinstance(r, dict) and isinstance(r.get("message_size_mb"), int | float)
        ]
        if not swept:
            return
        named = descriptive_name(run.name, swept)
        if run.tags.get("descriptive_name") == run.name:
            run.tags = {**run.tags, "descriptive_name": named}
        run.name = named

    def execute(self, run: Run, console: Optional["Console"] = None) -> RunResults:
        """
        Execute run end-to-end.

        This replaces the entire Ansible playbook flow.

        Args:
            run: Run to execute
            console: Rich Console for user-facing output (optional)

        Returns:
            RunResults with metrics and metadata

        Raises:
            ValidationError: If pre-execution validation fails
            TelemetryRefused: If the run's telemetry cannot be recorded at all
                (nothing expected, a topology built before declarations, or a
                source no collector here can serve); raised before any source starts
            TelemetryError: If a source fails to start, an expected node is not
                fresh before the workload, an expectation recorded nothing in
                the run window, or the export fails
            WorkloadError: If workload execution fails
        """
        logger.info(
            "run_starting",
            run_id=run.id,
            run_name=run.name,
        )

        # Phase 1: Validate
        errors = run.validate_ready()
        if errors:
            logger.error("run_validation_failed", errors=errors)
            raise ValidationError(errors)

        logger.info("run_validated")

        # Node sources this run started (appended before each start(), so a
        # start that fails part way is stopped too); the finally stops them.
        started: list[StartedSource] = []
        try:
            run.status = RunStatus.DEPLOYING
            logger.info(
                "topology_ready",
                topology_name=run.topology.name,
                platform=run.topology.platform,
                bandwidth_gbps=run.topology.measured_bandwidth_gbps,
            )

            telemetry_start_ms: int | None = None
            telemetry_stop_ms: int | None = None
            telemetry_on = bool(run.telemetry and run.telemetry.enabled and self.telemetry)
            expectations: Optional[Expectations] = None
            workload_sources: list[WorkloadTelemetrySource] = []

            # Phase 2: start every expected source and gate on per-node freshness
            # (docs/site/contributing/design/telemetry.md). A run with telemetry
            # off skips expectations entirely and records it as disabled.
            if telemetry_on:
                assert run.telemetry is not None and self.telemetry is not None
                expectations, workload_sources = self._expectations(run)
                if expectations.by_source:
                    # Only node sources read Prometheus; a run carried by
                    # workload sources alone needs no stack.
                    fresh_start = run.telemetry.fresh_start
                    if self.telemetry.ensure_running(fresh_start=fresh_start):
                        logger.info("telemetry_started", fresh=fresh_start)
                    else:
                        logger.info("telemetry_already_running")
                    telemetry_gate.start_sources(
                        self.telemetry,
                        expectations,
                        run.topology,
                        self._credential_store,
                        started,
                    )
                    # A started collector proves nothing: subscriptions can fail
                    # silently while the scrape target reports healthy. Every
                    # expected node must show a fresh sample before the workload.
                    telemetry_gate.require_fresh(started)

                # The run window opens only once every node is fresh.
                telemetry_start_ms = int(datetime.now(UTC).timestamp() * 1000)

            # Per-run OTLP collector (docs/site/contributing/design/otel-collection.md).
            # start() cleans up after itself on failure, so a raise here leaves
            # no container behind and no manifest (RunScope files it to debug/).
            if self._otel is not None:
                self._otel.start()

            # Everything from start() returning to stop() is covered: any
            # raise (a workload failure, Ctrl-C, a broker or unpack error)
            # aborts the collector, so no container outlives the run.
            # Impairments open inside that window (after start(), so the first
            # firing has a collector) and close before stop() and abort().
            try:
                # Phase 3: Execute workload
                run.status = RunStatus.RUNNING
                run.started_at = datetime.now(UTC)

                # A workload that owns its sizes hides the shared message_sizes,
                # which then still holds the CLI default it never runs; its
                # sizes reach the log only once it reports what it swept.
                start_fields: dict[str, object] = {"workload_kind": run.workload.kind}
                if not run.name_sizes_from_results:
                    start_fields["message_sizes"] = run.workload.message_sizes_mb
                logger.info("workload_starting", **start_fields)

                if self._impairments is not None:
                    self._impairments.open()
                    self._impairments.events.publish_lifecycle("run_start")
                if self._progress_broker is not None:
                    self._progress_broker.mark_run_start()
                try:
                    workload_output = self.workload_runner.run(run.workload, run.topology)
                finally:
                    if self._progress_broker is not None:
                        self._progress_broker.mark_run_end()

                # Unpack metrics and optional process logs / raw metrics data
                if isinstance(workload_output, WorkloadResult):
                    metrics = workload_output.metrics
                    process_logs = workload_output.process_logs
                    metrics_dataframe = workload_output.metrics_dataframe
                    plugin_manifest_artifacts = workload_output.manifest_artifacts
                else:
                    metrics = workload_output
                    process_logs = []
                    metrics_dataframe = None
                    plugin_manifest_artifacts = {}

                run.completed_at = datetime.now(UTC)
                run.status = RunStatus.COMPLETED
                if telemetry_start_ms is not None:
                    telemetry_stop_ms = int(run.completed_at.timestamp() * 1000)

                logger.info("workload_completed", jct_seconds=metrics.jct_seconds)

                # Success path: restore anything still held before stop()'s
                # sync(), so close-time spans are inside its barrier. A restore
                # failure raises into the except below, where close() is a
                # no-op and the collector is aborted once.
                if self._impairments is not None:
                    self._impairments.close(raise_errors=True)
            except BaseException as exc:
                # Restore first; a close-time error is logged, never raised over
                # the run's own failure (close() can still raise, e.g. writing
                # impairments.json). A BaseException from it (a SIGTERM deferred
                # during its restores) goes through: termination wins. abort()
                # runs either way.
                #
                # The exception: a workload that raised after a failed firing
                # cancelled it (docs/site/contributing/design/impairments.md#failures) stopped because of that
                # firing, so the impairment's error is the outcome, exactly as
                # it would have been at close() had the workload run on.
                stopped_by_impairment = (
                    self._impairments is not None
                    and isinstance(exc, Exception)
                    and self._impairments.workload_cancelled is not None
                )
                impairment_error: Optional[Exception] = None
                try:
                    if self._impairments is not None:
                        self._impairments.close(raise_errors=stopped_by_impairment)
                except Exception as close_exc:
                    if stopped_by_impairment and isinstance(close_exc, ImpairmentError):
                        impairment_error = close_exc
                    else:
                        logger.exception("impairments_close_failed_during_run_failure")
                finally:
                    if self._otel is not None:
                        self._otel.abort()
                if impairment_error is None and stopped_by_impairment:
                    # A failure on the publishing thread can cancel the
                    # workload before the session has recorded its error.
                    assert self._impairments is not None
                    impairment_error = ImpairmentError(self._impairments.workload_cancelled)
                if impairment_error is not None:
                    raise impairment_error from exc
                raise

            # The end-of-run freshness reading, as the window closes and before
            # the OTLP collector's stop (which can take tens of seconds and
            # would age a healthy node past its freshness budget): a node that
            # recorded early and went dark stopped collecting mid-run.
            end_of_run = telemetry_gate.read_end_of_run(started) if telemetry_on else None

            # Stop the collector only after the run window is closed above:
            # its shutdown (sync, sink drain, container stop, compaction) must
            # not inflate end_time, duration or the Prometheus export window.
            # A raise here (durable loss) is caught below and fails the run.
            otel_report = self._otel.stop() if self._otel is not None else None

            # Phase 4: the verdict. Every expected (source, node) and (source,
            # workload) must have recorded data in the run window, and every
            # node that recorded must have been fresh at the end of the run. A
            # failed verdict, including one whose data could not be read back,
            # is raised only once the manifest records it and the export has
            # run (after Phase 8).
            verdict: Optional[TelemetryVerdict] = None
            export_catalog: list[str] = []
            export_failure: Optional[str] = None
            if telemetry_on:
                assert expectations is not None
                assert telemetry_start_ms is not None and telemetry_stop_ms is not None
                assert end_of_run is not None
                verdict = telemetry_gate.judge(
                    started,
                    workload_sources,
                    expectations,
                    otel_report.manifest_block if otel_report is not None else None,
                    telemetry_start_ms,
                    telemetry_stop_ms,
                    end_of_run,
                )
                # timeseries.parquet holds the union of the started sources'
                # Prometheus catalogs; none at all means nothing to export. A
                # failed verdict still exports: the nodes that did record are
                # what a user needs to see why the others went dark, and
                # Prometheus only holds the window for so long.
                export_catalog = sorted(
                    {metric for s in started for metric in s.source.metric_catalog}
                    | set(health_metrics(s.source.name for s in started))
                )

            # Phase 5: Auto-extract topology metadata tags
            auto_tags = self._extract_topology_tags(run)

            # Record the sources that ran: the node sources started, and the
            # OTLP collector, which runs whether or not anything expects it.
            telemetry_sources = [s.source.name for s in started]
            if self._otel is not None:
                from fabricgym._infrastructure.telemetry.otlp_source import OtlpSource

                telemetry_sources.append(OtlpSource.name)
            if telemetry_sources:
                auto_tags["telemetry_sources"] = ",".join(telemetry_sources)

            # A workload that owns its sizes was named without them; name it
            # from what it actually swept, before the name reaches the results.
            self._name_from_swept_sizes(run, metrics)

            merged_tags = {**auto_tags, **run.tags}  # User tags override auto-tags
            logger.info("tags_extracted", auto_tags=auto_tags, user_tags=run.tags)

            # Phase 5b: Get next stable result_id via injected allocator.
            run.result_id = self._allocate_result_id()
            logger.info("assigned_result_id", id=run.result_id)

            # Phase 6: Create results
            topo_type_str = run.topology.platform
            node_map = {n.control_address: n.name for n in run.topology.nodes if n.control_address}
            # Capture environment here (A3: domain can't shell out).
            from fabricgym._infrastructure.environment import capture_environment

            results = RunResults(
                id=run.result_id,
                run_id=run.id,
                run_name=run.name,
                metrics=metrics,
                start_time=run.started_at,
                end_time=run.completed_at,
                git_sha=run.git_sha,
                environment=capture_environment(),
                topology_info={
                    "name": run.topology.name,
                    "type": topo_type_str,
                    "measured_bandwidth_gbps": run.topology.measured_bandwidth_gbps,
                    "node_map": node_map,
                    "topology_artifact": "topology.json",
                    "source": run.topology_source,
                },
                tags=merged_tags,
                workload_params=run.workload_params,
            )

            if otel_report is not None:
                results.telemetry_otel = otel_report.manifest_block
                results.warnings.extend(otel_report.warnings)
            if verdict is not None:
                results.telemetry = verdict.manifest_block()
                if not export_catalog:
                    results.telemetry_export_status = "none"
            else:
                results.telemetry = dict(telemetry_gate.DISABLED_BLOCK)

            # impairments.json itself is written by the session's close().
            if self._impairments is not None:
                results.artifacts["impairments"] = self._impairments.summary()
                results.warnings.extend(self._impairments.warning_lines())

            # Promote plugin output into the manifest blocks (see run_manifest).
            from fabricgym._domain.workloads.registry import default_registry

            try:
                workload_def = default_registry.get(run.workload.kind)
            except (KeyError, ValueError):
                workload_def = None
            apply_workload_output(
                results,
                metrics=metrics,
                manifest_artifacts=plugin_manifest_artifacts,
                workload=workload_def,
                workload_kind=run.workload.kind,
            )

            # Attach telemetry timestamps for storage layer
            if telemetry_start_ms:
                results._telemetry_start_ms = telemetry_start_ms  # type: ignore[attr-defined]
            if telemetry_stop_ms:
                results._telemetry_stop_ms = telemetry_stop_ms  # type: ignore[attr-defined]

            # Phase 7: Save results (if storage configured)
            if self.storage:
                logger.info("saving_results", run_id=results.run_id)
                saved_path = self.storage.save(results)
                logger.info("results_saved")

                if saved_path:
                    import json

                    from fabricgym._utils.atomic import atomic_write_text

                    topology_path = saved_path / "topology.json"
                    atomic_write_text(
                        topology_path,
                        json.dumps(run.topology.to_artifact_dict(), indent=2),
                    )
                    logger.info("topology_artifact_saved", path=str(topology_path))

                # Write process logs to results directory
                if process_logs and saved_path:
                    logs_dir = saved_path / "logs"
                    logs_dir.mkdir(exist_ok=True)
                    for plog in process_logs:
                        filename = (
                            f"rank{plog.rank_id}-{plog.rank_name}"
                            f"_msg{plog.message_size_mb}mb"
                            f"_rep{plog.repetition}.log"
                        )
                        log_path = logs_dir / filename
                        log_path.write_text(
                            f"=== STDOUT ===\n{plog.stdout}\n\n=== STDERR ===\n{plog.stderr}\n"
                        )
                    results.artifacts["process_logs"] = "logs/"
                    logger.info("process_logs_saved", count=len(process_logs), path=str(logs_dir))

                # Save the workload's raw metrics DataFrame, if it returned one
                if metrics_dataframe is not None and saved_path:
                    _save_metrics_dataframe(metrics_dataframe, saved_path, results.artifacts)

                # Phase 8: Export timeseries after directory exists.
                # Outcome is captured on `results.telemetry_export_status` and
                # re-saved into manifest.json so failed exports leave an on-disk
                # trace instead of vanishing into a logger.warning.
                if export_catalog:
                    export_status: str

                    # Leave an on-disk trace *before* the export starts: an
                    # OOM-kill or crash mid-export then reads as
                    # "in_progress" post-mortem instead of an absent key
                    # that's indistinguishable from "never attempted"
                    # (observed: a 26M-row export SIGKILLed by the OOM
                    # killer left a manifest with no status at all).
                    if saved_path is not None:
                        results.telemetry_export_status = "in_progress"
                        results.save_to_directory(
                            saved_path,
                            telemetry_timing=getattr(results, "_telemetry_timing", None),
                        )

                    try:
                        from fabricgym._infrastructure.telemetry import TimeseriesExporter

                        if run.telemetry is None:
                            raise ValueError("Telemetry config missing for timeseries export")

                        if saved_path is None:
                            raise ValueError("Results path not available for timeseries export")

                        exporter = TimeseriesExporter(
                            prometheus_url=run.telemetry.prometheus_url, step="1s"
                        )

                        export_result = exporter.export_experiment(
                            run_path=saved_path,
                            output_path=saved_path / "timeseries.parquet",
                            metrics=export_catalog,
                        )

                        logger.info(
                            "timeseries_exported",
                            rows=export_result.rows_exported,
                            metrics=export_result.metrics_exported,
                            size_mb=export_result.file_size_bytes / 1024 / 1024,
                        )

                        results.artifacts["timeseries_parquet"] = str(export_result.output_path)
                        export_status = "success"

                    except Exception as e:
                        logger.error(
                            "timeseries_export_failed",
                            error=str(e),
                            error_type=type(e).__name__,
                        )
                        export_status = f"failed: {e}"

                    results.telemetry_export_status = export_status

                    # Re-save manifest so the export outcome (and the
                    # timeseries_parquet artifact on success) reaches disk.
                    # Storage stashes the computed telemetry_timing dict on
                    # results during the initial save; reuse it here.
                    if saved_path is not None:
                        results.save_to_directory(
                            saved_path,
                            telemetry_timing=getattr(results, "_telemetry_timing", None),
                        )

                    # Telemetry loss is fatal: a run without its timeseries is
                    # not a result. It fails below, now that the manifest says
                    # why; the run directory stays, so the window can be
                    # re-exported.
                    if export_status != "success":
                        export_failure = (
                            f"Telemetry export failed: {export_status.removeprefix('failed: ')}\n\n"
                            "No timeseries.parquet was written, so the run is failed. "
                            "manifest.json:telemetry_export_status in the run directory "
                            "records the reason. While Prometheus still holds the window, "
                            f"recover with: fabricgym telemetry export {results.run_id}"
                        )

            # Fail a run whose expectations went unrecorded, now that the
            # manifest (when there is storage) records which and what the
            # recorded nodes exported; an export failure on top is appended
            # with its recovery command.
            if verdict is not None and not verdict.passed:
                failure = verdict.failure(started)
                if export_failure is not None:
                    raise type(failure)(f"{failure}\n\n{export_failure}")
                raise failure
            if export_failure is not None:
                from fabricgym._application.exceptions import TelemetryError

                raise TelemetryError(export_failure)

            run.results = results

            logger.info(
                "run_completed",
                run_id=run.id,
                duration_seconds=results.duration_seconds,
            )

            return results

        except Exception as e:
            run.status = RunStatus.FAILED
            logger.error(
                "run_failed",
                run_id=run.id,
                error=str(e),
                error_type=type(e).__name__,
            )
            raise

        finally:
            # Every started source stops, on every way the run ends: a managed
            # gNMI collector's subscriptions would otherwise keep polling the
            # switches (docs/site/contributing/design/installation.md#telemetry-ownership).
            # An attached source's stop leaves its collector to the session's
            # teardown. The telemetry stack itself is NOT stopped: it persists
            # across runs for metrics history ('fabricgym telemetry stop' ends
            # it). The topology is left for the user to inspect.
            telemetry_gate.stop_sources(started)

    def _expectations(self, run: Run) -> "tuple[Expectations, list[WorkloadTelemetrySource]]":
        """The run's expectations, and the workload sources that check its share.

        Raises:
            TelemetryRefused: Nothing would be recorded, the topology was built
                before nodes declared telemetry, or the workload declares
                sources this run has no collector to receive.
        """
        from fabricgym._domain.telemetry_expectations import TelemetryRefused, expectations_for
        from fabricgym._domain.workloads.registry import default_registry
        from fabricgym._infrastructure.telemetry import workload_sources

        try:
            declared = list(default_registry.get(run.workload.kind).telemetry)
        except (KeyError, ValueError):
            declared = []  # an unregistered workload declares nothing
        expectations = expectations_for(run.topology.nodes, declared)
        sources = workload_sources(sorted(expectations.workload))
        if sources and self._otel is None:
            raise TelemetryRefused(
                f"The workload declares {', '.join(sorted(expectations.workload))} telemetry, "
                "and this run has no OTLP collector to receive it (pass `otel`)."
            )
        return expectations, sources
