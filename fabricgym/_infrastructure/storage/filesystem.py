"""
Filesystem-based results storage using existing fabricgym._results library.

Adapts fabricgym._results.ResultManager to work with new Pydantic models.
"""

from datetime import datetime
from pathlib import Path
from typing import Optional

import structlog

from fabricgym._domain.results import RunResults
from fabricgym._domain.schemas_v3 import ManifestV3
from fabricgym._results import ResultManager
from fabricgym._results.run_scope import RunScope

logger = structlog.get_logger(__name__)


class StorageError(Exception):
    """Storage operation failed.

    Since: v1.0.0
    """

    pass


class FileSystemRepository:
    """
    Store experiment results using existing fabricgym._results library.

    Wraps ResultManager to work with our Pydantic RunResults models.
    Provides all existing features: protection, query, aggregation, etc.

    Example:
        ```python {.illustrative}
        from fabricgym.trials import FileSystemRepository

        repo = FileSystemRepository()
        repo.save(results)  # a RunResults; stored through ResultManager
        ```

    Since: v1.0.0
    """

    def __init__(self, results_root: Optional[Path] = None):
        """
        Initialize repository using fabricgym._results.ResultManager.

        Args:
            results_root: The results root (passed to ResultManager): runs go in
                its ``runs/``, reports and the other results files beside them.
                Defaults to ``FABRICGYM_RESULTS_ROOT``, the ``results.base_dir``
                setting, or ``<workspace>/results``.
        """
        # Use existing ResultManager (handles env vars, path resolution, etc.)
        self.manager = ResultManager(results_root=results_root)
        """The underlying results-tree manager, for what this class does not
        wrap: ``manager.results_root`` is the resolved results root,
        ``manager.runs_dir`` its ``runs/``, and runs can be listed or looked up
        through it. Prefer the repository's own methods where one exists."""

        logger.info(
            "filesystem_repository_initialized",
            results_root=str(self.manager.results_root),
            using="fabricgym._results.ResultManager",
        )

    def run_scope(self, run_id: str) -> RunScope:
        """Claim ``<runs_dir>/<run_id>/`` for the duration of the run.

        The capability the orchestrator's ``ResultsRepository`` declares
        optionally: entering creates the directory (plus a PID marker) so
        artifacts can be written into it while the run is still in
        progress; exiting keeps it if a manifest was committed, removes it
        if empty, and moves it to the debug root if it has content but no
        manifest.

        ``save()`` later re-uses this same directory rather than allocating
        a second one, because ``_allocate_run_dir`` recognizes the marker
        as belonging to this process.
        """
        return self.manager.run_scope(run_id)

    def save(self, results: RunResults) -> Path:
        """
        Save experiment results using fabricgym._results library.

        Args:
            results: RunResults to save

        Returns:
            Path to saved results directory

        Raises:
            StorageError: If save fails
        """
        logger.info("saving_results", run_id=results.run_id, run_name=results.run_name)

        try:
            # Parse run_id back to datetime so the directory name matches the Run ID
            try:
                run_ts = datetime.strptime(results.run_id, "%Y-%m-%dT%H-%M-%S").replace(
                    tzinfo=datetime.now().astimezone().tzinfo
                )
            except ValueError:
                run_ts = None

            # Use existing ResultManager to create directory structure.
            # Pass the orchestrator's pre-allocated ID so create_run doesn't
            # call get_next_id() a second time — otherwise every run burns
            # two counter slots and the visible run-id sequence jumps by 2.
            # The experiment name is no longer passed in — it lives in the
            # manifest tags written by save_to_directory below.
            result_run = self.manager.create_run(timestamp=run_ts, id=results.id)

            # create_run may have advanced to the next free second if another
            # run already owns this one (two runs can finish inside a single
            # second). The manifest embeds run_id and runs are looked up by
            # directory name, so the two must not drift apart.
            if results.run_id != result_run.path.name:
                logger.info(
                    "run_id_advanced_to_free_directory",
                    requested=results.run_id,
                    allocated=result_run.path.name,
                )
                results.run_id = result_run.path.name

            # Record Prometheus timing — only when telemetry was actually collected
            prom_start = getattr(results, "_telemetry_start_ms", None)
            prom_stop = getattr(results, "_telemetry_stop_ms", None)
            if prom_start is not None:
                result_run.record_prometheus_start(timestamp_ms=prom_start)
            if prom_stop is not None:
                result_run.record_prometheus_stop(timestamp_ms=prom_stop)

            # Collect telemetry timing for manifest
            telemetry_timing = {
                "prometheus_start_ms": result_run.metadata.get("prometheus_start_ms"),
                "prometheus_stop_ms": result_run.metadata.get("prometheus_stop_ms"),
                "prometheus_duration_ms": result_run.metadata.get("prometheus_duration_ms"),
                "prometheus_start_iso": result_run.metadata.get("prometheus_start_iso"),
                "prometheus_stop_iso": result_run.metadata.get("prometheus_stop_iso"),
            }

            # Stash the computed timing dict so the orchestrator can re-save
            # the manifest later (after the Prometheus export step) without
            # losing telemetry_timing or having to recompute the ISO/duration
            # fields itself.
            results._telemetry_timing = telemetry_timing  # type: ignore[attr-defined]

            # Save everything to manifest.json (includes timing now)
            results.save_to_directory(result_run.path, telemetry_timing=telemetry_timing)

            logger.info("results_saved", path=str(result_run.path))
            return result_run.path

        except Exception as e:
            logger.error("results_save_failed", error=str(e))
            raise StorageError(f"Failed to save results: {e}") from e

    def load(self, run_id: str) -> ManifestV3:
        """
        Load a run's manifest, validated against the manifest model.

        Args:
            run_id: Run timestamp

        Returns:
            The run's manifest as a ManifestV3.

        Raises:
            StorageError: If load fails
        """
        logger.debug("loading_results", run_id=run_id)

        try:
            result_run = self.manager.get_run(run_id)
            if not result_run:
                raise StorageError(f"Results not found: {run_id}")

            manifest_path = result_run.path / "manifest.json"
            if not manifest_path.exists():
                raise StorageError(f"Manifest not found: {manifest_path}")

            with open(manifest_path) as f:
                results = ManifestV3.model_validate_json(f.read())

            logger.debug("results_loaded", run_id=run_id)
            return results

        except Exception as e:
            logger.error("results_load_failed", error=str(e))
            raise StorageError(f"Failed to load results: {e}") from e

    def list_runs(self) -> list[str]:
        """
        List all run IDs using fabricgym._results.ResultManager.

        Returns:
            List of run IDs (timestamps)
        """
        return [run.run_dir.name for run in self.manager.list_runs()]

    def get_latest_run(self) -> Optional[str]:
        """
        Get most recent run ID.

        Returns:
            Run ID or None
        """
        result_run = self.manager.get_latest_run()
        return result_run.run_dir.name if result_run else None
