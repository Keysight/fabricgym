"""Unit tests for RunOrchestrator."""

from unittest.mock import Mock

import pytest

from fabricgym._application.orchestrator import RunOrchestrator
from fabricgym._domain.fabric.deployed import (
    DeployedTopology,
    DeploymentState,
)
from fabricgym._domain.results import WorkloadMetrics
from fabricgym._domain.run import Run
from fabricgym._infrastructure.workloads.process_log import ProcessLog, WorkloadResult


def _make_empty_deployed() -> DeployedTopology:
    """Create a DeployedTopology with zero hosts (for validation error testing)."""
    return DeployedTopology(
        name="invalid-topology",
        state=DeploymentState.DEPLOYED,
        platform="containerlab",
        nodes=[],
        links=[],
        measured_bandwidth_gbps=None,
    )


class TestRunOrchestrator:
    """Test RunOrchestrator."""

    @pytest.fixture
    def mock_runner(self):
        """Create mock workload runner."""
        runner = Mock()
        runner.run.return_value = WorkloadMetrics(jct_seconds=12.34, throughput_gbps=95.5)
        return runner

    @pytest.fixture
    def valid_experiment(self, minimal_topology, traffic_workload):
        """Create a valid experiment for testing."""
        return Run(
            name="test-exp",
            topology=minimal_topology,
            workload=traffic_workload,
        )

    def test_execute_success(self, valid_experiment, mock_runner):
        """Test successful experiment execution."""
        orchestrator = RunOrchestrator(workload_runner=mock_runner)

        result = orchestrator.execute(valid_experiment)

        # Verify result
        assert result.run_id == valid_experiment.id
        assert result.metrics.jct_seconds == 12.34

        # Verify workload runner called
        mock_runner.run.assert_called_once()

    def test_a_workload_that_owns_its_sizes_is_named_from_what_it_swept(
        self, valid_experiment, mock_runner
    ):
        mock_runner.run.return_value = WorkloadMetrics(
            jct_seconds=0.03,
            sweep_results=[{"message_size_mb": 32.015625}, {"message_size_mb": 64.0078125}],
        )
        valid_experiment.name_sizes_from_results = True
        valid_experiment.tags = {"descriptive_name": valid_experiment.name}

        result = RunOrchestrator(workload_runner=mock_runner).execute(valid_experiment)

        assert result.run_name == "test-exp_32-64mb"
        assert result.tags["descriptive_name"] == "test-exp_32-64mb"

    def test_a_workload_that_owns_its_sizes_does_not_log_the_shared_default(
        self, valid_experiment, mock_runner
    ):
        # The shared message_sizes is hidden for such a workload, so it still
        # holds the CLI default (256), which the workload never runs.
        from structlog.testing import capture_logs

        valid_experiment.name_sizes_from_results = True
        with capture_logs() as logs:
            RunOrchestrator(workload_runner=mock_runner).execute(valid_experiment)

        (starting,) = [e for e in logs if e["event"] == "workload_starting"]
        assert "message_sizes" not in starting

    def test_a_workload_using_the_shared_sizes_logs_them(self, valid_experiment, mock_runner):
        from structlog.testing import capture_logs

        with capture_logs() as logs:
            RunOrchestrator(workload_runner=mock_runner).execute(valid_experiment)

        (starting,) = [e for e in logs if e["event"] == "workload_starting"]
        assert starting["message_sizes"] == valid_experiment.workload.message_sizes_mb

    def test_a_user_set_descriptive_name_is_kept(self, valid_experiment, mock_runner):
        mock_runner.run.return_value = WorkloadMetrics(
            jct_seconds=0.03, sweep_results=[{"message_size_mb": 32.0}]
        )
        valid_experiment.name_sizes_from_results = True
        valid_experiment.tags = {"descriptive_name": "my-own-name"}

        result = RunOrchestrator(workload_runner=mock_runner).execute(valid_experiment)

        assert result.run_name == "test-exp_32mb"
        assert result.tags["descriptive_name"] == "my-own-name"

    def test_a_run_not_asking_for_swept_sizes_keeps_its_name(self, valid_experiment, mock_runner):
        mock_runner.run.return_value = WorkloadMetrics(
            jct_seconds=0.03, sweep_results=[{"message_size_mb": 32.0}]
        )
        result = RunOrchestrator(workload_runner=mock_runner).execute(valid_experiment)
        assert result.run_name == "test-exp"

    def test_pydantic_validates_at_construction(self, mock_runner, traffic_workload):
        """Test that Pydantic catches invalid experiments at construction time."""
        from pydantic import ValidationError as PydanticValidationError

        invalid_topology = _make_empty_deployed()

        # Pydantic should raise ValidationError during Run construction
        with pytest.raises(PydanticValidationError) as exc_info:
            Run(
                name="test",
                topology=invalid_topology,
                workload=traffic_workload,
            )

        # Verify error message mentions endpoint requirement
        assert "requires 2 endpoints" in str(exc_info.value) or "only 0" in str(exc_info.value)

    def test_execute_workload_failure(self, valid_experiment, mock_runner):
        """Test handling of workload failures."""
        from fabricgym._application.exceptions import WorkloadError

        mock_runner.run.side_effect = WorkloadError("iperf3 failed")

        orchestrator = RunOrchestrator(workload_runner=mock_runner)

        with pytest.raises(WorkloadError):
            orchestrator.execute(valid_experiment)

    def test_execute_sets_experiment_status(self, valid_experiment, mock_runner):
        """Test that experiment status is updated during execution."""
        orchestrator = RunOrchestrator(workload_runner=mock_runner)

        result = orchestrator.execute(valid_experiment)

        # Verify status progression
        assert valid_experiment.status.value == "completed"
        assert valid_experiment.started_at is not None
        assert valid_experiment.completed_at is not None

    def test_execute_populates_result_topology_info(self, valid_experiment, mock_runner):
        """Test that topology info is included in results."""
        orchestrator = RunOrchestrator(workload_runner=mock_runner)

        result = orchestrator.execute(valid_experiment)

        assert "name" in result.topology_info
        assert "type" in result.topology_info
        assert "measured_bandwidth_gbps" in result.topology_info
        assert result.topology_info["measured_bandwidth_gbps"] == 25.0

    @pytest.mark.parametrize("fresh_start", [False, True])
    def test_execute_ensures_the_stack_for_node_sources(
        self, mock_runner, traffic_workload, fresh_start, monkeypatch
    ):
        """The stack is ensured (restarted when fresh_start) and never stopped."""
        from fabricgym._application import telemetry_gate
        from fabricgym._domain.telemetry import TelemetryConfig
        from tests.unit.application.telemetry_fakes import FakeManager, FakeSource, topology_with

        monkeypatch.setattr(telemetry_gate, "FRESHNESS_TIMEOUT_S", 0.0)
        manager = FakeManager(FakeSource("gnmi"))
        manager.ensure_running = Mock(return_value=True)  # type: ignore[method-assign]
        run = Run(
            name="test-exp",
            topology=topology_with({"s1": ["gnmi"]}),
            workload=traffic_workload,
            telemetry=TelemetryConfig(enabled=True, fresh_start=fresh_start),
        )

        RunOrchestrator(workload_runner=mock_runner, telemetry=manager).execute(run)

        manager.ensure_running.assert_called_once_with(fresh_start=fresh_start)

    def test_execute_with_results_storage(self, valid_experiment, mock_runner, tmp_path):
        """Test execution with results storage."""
        from fabricgym._application.orchestrator import ResultsRepository

        mock_storage = Mock(spec=ResultsRepository)
        mock_storage.save.return_value = tmp_path

        orchestrator = RunOrchestrator(workload_runner=mock_runner, storage=mock_storage)

        result = orchestrator.execute(valid_experiment)

        # Storage should save results
        mock_storage.save.assert_called_once()
        # Followup #13: orchestrator writes topology.json sibling to manifest.
        assert (tmp_path / "topology.json").exists()

    def test_execute_without_telemetry(self, valid_experiment, mock_runner):
        """Test execution without telemetry (None)."""
        valid_experiment.telemetry = None

        orchestrator = RunOrchestrator(workload_runner=mock_runner, telemetry=None)

        result = orchestrator.execute(valid_experiment)

        # Should complete successfully without telemetry
        assert result is not None

    def test_execute_with_telemetry_disabled(self, valid_experiment, mock_runner):
        """Test execution with telemetry disabled in config."""
        from fabricgym._domain.telemetry import TelemetryConfig

        mock_telemetry = Mock()
        # Use real TelemetryConfig with enabled=False
        valid_experiment.telemetry = TelemetryConfig(enabled=False)

        orchestrator = RunOrchestrator(workload_runner=mock_runner, telemetry=mock_telemetry)

        result = orchestrator.execute(valid_experiment)

        # Telemetry should not be started when disabled
        mock_telemetry.start.assert_not_called()

    def test_execute_preserves_experiment_tags(self, valid_experiment, mock_runner):
        """Test that user tags are preserved and auto-tags are added."""
        # Add user tags to experiment
        valid_experiment.tags = {
            "run": "baseline",
            "optimizer": "sgd",
            "traffic_pattern": "incast",
        }

        orchestrator = RunOrchestrator(workload_runner=mock_runner)

        result = orchestrator.execute(valid_experiment)

        # Verify user tags are preserved
        assert result.tags["run"] == "baseline"
        assert result.tags["optimizer"] == "sgd"
        assert result.tags["traffic_pattern"] == "incast"

        # Verify auto-extracted tags are added
        assert "topology_type" in result.tags
        assert result.tags["topology_type"] == "containerlab"

        assert result.tags["fabric"] == valid_experiment.topology.name

    @pytest.mark.parametrize("name", ["link-failure-clos", "clos-4h", "rack_a", "lab"])
    def test_the_fabric_tag_is_the_whole_topology_name(self, valid_experiment, mock_runner, name):
        valid_experiment.topology = valid_experiment.topology.model_copy(update={"name": name})

        result = RunOrchestrator(workload_runner=mock_runner).execute(valid_experiment)

        assert result.tags["fabric"] == name

    def test_a_user_fabric_tag_wins_over_the_topology_name(self, valid_experiment, mock_runner):
        valid_experiment.tags = {"fabric": "mine"}

        result = RunOrchestrator(workload_runner=mock_runner).execute(valid_experiment)

        assert result.tags["fabric"] == "mine"

    def test_execute_hoists_declared_plugin_artifact_with_qualified_slug(
        self, minimal_topology, tmp_path
    ):
        """Runner-emitted artifacts whose slug matches the plugin's
        declared ``ArtifactSpec`` must land in
        ``result.plugin_artifacts`` keyed by ``vendor.name.slug`` and
        carrying the spec's display metadata. The contract is "declare
        what you emit", and the manifest is self-describing so readers
        don't need plugin discovery."""
        from fabricgym._domain.run import Run
        from fabricgym._domain.workload import Workload
        from fabricgym._domain.workloads.registry import (
            ArtifactSpec,
            WorkloadDefinition,
            default_registry,
        )

        defn = WorkloadDefinition(
            vendor="testvendor",
            name="probeplug",
            description="Synthetic plugin used only for this test.",
            provides=[],
            params=[],
            runner_factory=lambda ctx: Mock(),
            requires_topology=False,
            artifacts=[
                ArtifactSpec(
                    slug="trial_uuid",
                    name="Trial UUID",
                    show_in_results_show=True,
                ),
            ],
        )

        saved = dict(default_registry._workloads)
        try:
            default_registry._workloads.clear()
            default_registry.register(defn)

            workload = Workload(kind="probeplug", message_sizes_mb=[1.0])
            experiment = Run(
                name="probe",
                topology=minimal_topology,
                workload=workload,
            )

            mock_runner = Mock()
            mock_runner.run.return_value = WorkloadMetrics(
                jct_seconds=1.0,
                throughput_gbps=10.0,
                artifacts={"trial_uuid": "abc-123"},
            )

            result = RunOrchestrator(workload_runner=mock_runner).execute(experiment)

            assert "testvendor.probeplug.trial_uuid" in result.plugin_artifacts
            entry = result.plugin_artifacts["testvendor.probeplug.trial_uuid"]
            assert entry.value == "abc-123"
            assert entry.name == "Trial UUID"
            assert entry.show_in_results_show is True
            # And the legacy `artifacts` dict is *not* polluted with the
            # plugin entry — plugin metadata lives in plugin_artifacts.
            assert "trial_uuid" not in result.artifacts
            assert "testvendor.probeplug.trial_uuid" not in result.artifacts
        finally:
            default_registry._workloads.clear()
            default_registry._workloads.update(saved)

    def test_execute_drops_undeclared_plugin_artifact(self, minimal_topology):
        """Anything the runner stashed on ``metrics.artifacts`` that the
        plugin didn't declare via an ``ArtifactSpec`` must be dropped
        (with a warning) — the manifest only carries artifacts the
        plugin has committed to surfacing."""
        from fabricgym._domain.run import Run
        from fabricgym._domain.workload import Workload
        from fabricgym._domain.workloads.registry import (
            ArtifactSpec,
            WorkloadDefinition,
            default_registry,
        )

        defn = WorkloadDefinition(
            vendor="testvendor",
            name="probeplug",
            description="Synthetic plugin used only for this test.",
            provides=[],
            params=[],
            runner_factory=lambda ctx: Mock(),
            requires_topology=False,
            artifacts=[
                ArtifactSpec(slug="declared_slug", name="Declared", show_in_results_show=True),
            ],
        )

        saved = dict(default_registry._workloads)
        try:
            default_registry._workloads.clear()
            default_registry.register(defn)

            workload = Workload(kind="probeplug", message_sizes_mb=[1.0])
            experiment = Run(
                name="probe",
                topology=minimal_topology,
                workload=workload,
            )

            mock_runner = Mock()
            mock_runner.run.return_value = WorkloadMetrics(
                jct_seconds=1.0,
                throughput_gbps=10.0,
                artifacts={"undeclared_slug": "should-not-appear"},
            )

            result = RunOrchestrator(workload_runner=mock_runner).execute(experiment)

            assert result.plugin_artifacts == {}
        finally:
            default_registry._workloads.clear()
            default_registry._workloads.update(saved)

    def test_execute_writes_process_logs(self, valid_experiment, tmp_path):
        """Test that process logs are written to results directory."""
        from fabricgym._application.orchestrator import ResultsRepository

        # Runner returns WorkloadResult with logs
        mock_runner = Mock()
        mock_runner.run.return_value = WorkloadResult(
            metrics=WorkloadMetrics(jct_seconds=12.34, throughput_gbps=95.5),
            process_logs=[
                ProcessLog(
                    rank_id=0,
                    rank_name="host1",
                    message_size_mb=256,
                    repetition=1,
                    stdout='{"status": "SUCCESS"}',
                    stderr="debug output here",
                ),
                ProcessLog(
                    rank_id=1,
                    rank_name="host2",
                    message_size_mb=256,
                    repetition=1,
                    stdout='{"status": "SUCCESS"}',
                    stderr="",
                ),
            ],
        )

        # Storage returns a real path
        mock_storage = Mock(spec=ResultsRepository)
        mock_storage.save.return_value = tmp_path

        orchestrator = RunOrchestrator(workload_runner=mock_runner, storage=mock_storage)

        result = orchestrator.execute(valid_experiment)

        # Verify log files were written
        logs_dir = tmp_path / "logs"
        assert logs_dir.exists()
        log_files = sorted(logs_dir.iterdir())
        assert len(log_files) == 2

        # Check content of first log file
        rank0_log = logs_dir / "rank0-host1_msg256mb_rep1.log"
        assert rank0_log.exists()
        content = rank0_log.read_text()
        assert "=== STDOUT ===" in content
        assert '{"status": "SUCCESS"}' in content
        assert "=== STDERR ===" in content
        assert "debug output here" in content

        # Check artifacts reference
        assert result.artifacts["process_logs"] == "logs/"

    def test_execute_no_logs_without_workload_result(self, valid_experiment, mock_runner, tmp_path):
        """Test that no logs directory is created for plain WorkloadMetrics."""
        from fabricgym._application.orchestrator import ResultsRepository

        mock_storage = Mock(spec=ResultsRepository)
        mock_storage.save.return_value = tmp_path

        orchestrator = RunOrchestrator(workload_runner=mock_runner, storage=mock_storage)

        result = orchestrator.execute(valid_experiment)

        # No logs directory should be created
        logs_dir = tmp_path / "logs"
        assert not logs_dir.exists()
        assert "process_logs" not in result.artifacts


class TestTelemetryExportStatusCapture:
    """The post-workload Prometheus-export step used to swallow
    TimeseriesExporter failures with a bare logger.warning, so failed exports
    left manifest.json with no trace and runs looked successful even when no
    timeseries.parquet was written. Telemetry loss is fatal: a failed export
    fails the run, and the manifest still records why."""

    @pytest.fixture(autouse=True)
    def _fast_gate(self, monkeypatch):
        from fabricgym._application import telemetry_gate

        monkeypatch.setattr(telemetry_gate, "FRESHNESS_TIMEOUT_S", 0.0)

    @pytest.fixture
    def mock_runner(self):
        runner = Mock()
        runner.run.return_value = WorkloadMetrics(jct_seconds=1.0, throughput_gbps=10.0)
        return runner

    @pytest.fixture
    def valid_experiment(self, traffic_workload):
        from tests.unit.application.telemetry_fakes import topology_with

        return Run(
            name="test-exp",
            topology=topology_with({"s1": ["gnmi"]}),
            workload=traffic_workload,
        )

    def _enable_telemetry(self, experiment):
        from fabricgym._domain.telemetry import TelemetryConfig

        experiment.telemetry = TelemetryConfig(enabled=True)

    def _mock_telemetry(self):
        from tests.unit.application.telemetry_fakes import FakeManager, FakeSource

        return FakeManager(FakeSource("gnmi", catalog=["gnmi_interface_in_octets"]))

    def _make_storage(self, run_dir):
        """Storage mock that actually writes manifest.json so we can verify
        the export status reaches disk, not just the in-memory result."""
        from fabricgym._application.orchestrator import ResultsRepository

        def fake_save(results):
            results.save_to_directory(run_dir)
            return run_dir

        storage = Mock(spec=ResultsRepository)
        storage.save.side_effect = fake_save
        return storage

    def test_export_failure_fails_the_run(
        self, valid_experiment, mock_runner, tmp_path, monkeypatch
    ):
        from fabricgym._infrastructure.telemetry import ExportError

        class _FailingExporter:
            def __init__(self, **_):
                pass

            def export_experiment(self, **_):
                raise ExportError("No metrics data retrieved from Prometheus")

        monkeypatch.setattr(
            "fabricgym._infrastructure.telemetry.TimeseriesExporter", _FailingExporter
        )

        self._enable_telemetry(valid_experiment)
        orchestrator = RunOrchestrator(
            workload_runner=mock_runner,
            telemetry=self._mock_telemetry(),
            storage=self._make_storage(tmp_path),
        )

        from fabricgym._application.exceptions import TelemetryError
        from fabricgym._domain.run import RunStatus

        with pytest.raises(TelemetryError, match="No metrics data") as exc_info:
            orchestrator.execute(valid_experiment)

        assert "fabricgym telemetry export" in str(exc_info.value)
        assert valid_experiment.status == RunStatus.FAILED

    def test_export_failure_persisted_to_manifest(
        self, valid_experiment, mock_runner, tmp_path, monkeypatch
    ):
        """The whole point: users read manifest.json, not Python objects."""
        import json

        from fabricgym._infrastructure.telemetry import ExportError

        class _FailingExporter:
            def __init__(self, **_):
                pass

            def export_experiment(self, **_):
                raise ExportError("No metrics data retrieved from Prometheus")

        monkeypatch.setattr(
            "fabricgym._infrastructure.telemetry.TimeseriesExporter", _FailingExporter
        )

        self._enable_telemetry(valid_experiment)
        orchestrator = RunOrchestrator(
            workload_runner=mock_runner,
            telemetry=self._mock_telemetry(),
            storage=self._make_storage(tmp_path),
        )

        from fabricgym._application.exceptions import TelemetryError

        with pytest.raises(TelemetryError):
            orchestrator.execute(valid_experiment)

        manifest = json.loads((tmp_path / "manifest.json").read_text())
        assert manifest.get("telemetry_export_status", "").startswith("failed:")

    def test_export_success_recorded(self, valid_experiment, mock_runner, tmp_path, monkeypatch):
        from fabricgym._infrastructure.telemetry import ExportResult

        class _SuccessExporter:
            def __init__(self, **_):
                pass

            def export_experiment(self, *, run_path, output_path, **_):
                output_path.write_bytes(b"")
                return ExportResult(
                    output_path=output_path,
                    rows_exported=100,
                    metrics_exported=5,
                    file_size_bytes=1024,
                    duration_seconds=0.5,
                )

        monkeypatch.setattr(
            "fabricgym._infrastructure.telemetry.TimeseriesExporter", _SuccessExporter
        )

        self._enable_telemetry(valid_experiment)
        orchestrator = RunOrchestrator(
            workload_runner=mock_runner,
            telemetry=self._mock_telemetry(),
            storage=self._make_storage(tmp_path),
        )

        result = orchestrator.execute(valid_experiment)

        assert result.telemetry_export_status == "success"


class TestIdAllocatorInjection:
    """A7: orchestrator must accept an injected id allocator."""

    @pytest.fixture
    def mock_runner(self):
        runner = Mock()
        runner.run.return_value = WorkloadMetrics(jct_seconds=1.0, throughput_gbps=10.0)
        return runner

    @pytest.fixture
    def valid_experiment(self, minimal_topology, traffic_workload):
        return Run(
            name="test-exp",
            topology=minimal_topology,
            workload=traffic_workload,
        )

    def test_injected_allocator_is_used(self, valid_experiment, mock_runner):
        calls: list[int] = []

        def alloc() -> int:
            calls.append(1)
            return 42

        orchestrator = RunOrchestrator(
            workload_runner=mock_runner,
            id_allocator=alloc,
        )
        orchestrator.execute(valid_experiment)

        assert calls == [1]
        assert valid_experiment.result_id == 42

    def test_monotonic_fallback_when_no_storage_no_allocator(self, valid_experiment, mock_runner):
        """Storage-less runs previously always got result_id=1, causing
        duplicates across runs. The fallback now advances monotonically."""
        orchestrator = RunOrchestrator(workload_runner=mock_runner)
        orchestrator.execute(valid_experiment)
        first = valid_experiment.result_id
        valid_experiment.completed_at = None  # reset minimal state for a second run
        valid_experiment.status = valid_experiment.status.__class__("created")
        orchestrator.execute(valid_experiment)
        second = valid_experiment.result_id
        assert first != second
        assert second == first + 1


def test_a_metrics_frame_without_a_metric_column_still_saves_cleanly(tmp_path):
    import pandas as pd
    from structlog.testing import capture_logs

    from fabricgym._application.orchestrator import _save_metrics_dataframe

    artifacts: dict = {}
    with capture_logs() as logs:
        _save_metrics_dataframe(pd.DataFrame({"value": [1.0, 2.0]}), tmp_path, artifacts)
    assert (tmp_path / "metrics.parquet").exists()
    assert artifacts == {"metrics_dataframe": "metrics.parquet"}
    assert not [e for e in logs if e["event"] == "metrics_dataframe_save_failed"]


def test_a_metrics_frame_that_cannot_be_written_is_not_recorded(tmp_path):
    import pandas as pd
    from structlog.testing import capture_logs

    from fabricgym._application.orchestrator import _save_metrics_dataframe

    artifacts: dict = {}
    with capture_logs() as logs:
        _save_metrics_dataframe(pd.DataFrame({"metric": ["m"]}), tmp_path / "missing", artifacts)
    assert artifacts == {}
    assert [e["event"] for e in logs if e["log_level"] == "warning"] == [
        "metrics_dataframe_save_failed"
    ]
