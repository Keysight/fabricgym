"""Tests for RunOrchestrator with DeployedTopology."""

from unittest.mock import MagicMock

from fabricgym._application.orchestrator import RunOrchestrator
from fabricgym._domain.fabric.deployed import (
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.results import WorkloadMetrics


def _make_deployed() -> DeployedTopology:
    return DeployedTopology(
        name="test",
        state=DeploymentState.DEPLOYED,
        platform="containerlab",
        measured_bandwidth_gbps=100.0,
        nodes=[
            DeployedNode(
                name="host1",
                role=NodeRole.HOST,
                tier=-1,
                group="leaf1",
                profile="l",
                kind="linux",
                nos_version="1",
                fabric_ip="10.1.1.2",
                control_address="172.20.0.5",
                interfaces=[],
                executor=ExecutorConfig.model_validate({"type": "docker", "container_id": "c1"}),
            )
        ],
        links=[],
        platform_stash={},
    )


class TestOrchestratorWithDeployedTopology:
    def _make_experiment_mock(self) -> MagicMock:
        """Create a properly-configured experiment mock for the orchestrator."""
        experiment = MagicMock()
        experiment.topology = _make_deployed()
        experiment.workload = MagicMock()
        experiment.validate_ready.return_value = []
        experiment.tags = {}
        experiment.telemetry = None
        experiment.name = "trial-a"
        experiment.result_id = 1
        experiment.workload_params = {}
        # RunResults requires string values for run_id and git_sha
        experiment.id = "2026-01-01T00-00-00"
        experiment.git_sha = "abc123"
        return experiment

    def test_executes_with_deployed_topology(self):
        mock_runner = MagicMock()
        mock_runner.run.return_value = WorkloadMetrics(
            jct_seconds=1.0,
            throughput_gbps=10.0,
            total_data_transferred_bytes=1_000_000,
        )
        orchestrator = RunOrchestrator(workload_runner=mock_runner)
        experiment = self._make_experiment_mock()

        orchestrator.execute(experiment)

        mock_runner.run.assert_called_once()

    def test_workload_runner_called_with_deployed_topology(self):
        mock_runner = MagicMock()
        deployed = _make_deployed()
        mock_runner.run.return_value = WorkloadMetrics(
            jct_seconds=2.0,
            throughput_gbps=50.0,
            total_data_transferred_bytes=5_000_000,
        )
        orchestrator = RunOrchestrator(workload_runner=mock_runner)
        experiment = self._make_experiment_mock()
        experiment.topology = deployed

        orchestrator.execute(experiment)

        call_args = mock_runner.run.call_args
        assert call_args[0][1] is deployed  # topology passed as second positional arg

    def test_topology_info_uses_platform_not_type(self):
        mock_runner = MagicMock()
        mock_runner.run.return_value = WorkloadMetrics(
            jct_seconds=1.0,
            throughput_gbps=10.0,
            total_data_transferred_bytes=1_000_000,
        )
        orchestrator = RunOrchestrator(workload_runner=mock_runner)
        experiment = self._make_experiment_mock()

        results = orchestrator.execute(experiment)

        assert results.topology_info["type"] == "containerlab"
        assert results.topology_info["name"] == "test"
        assert results.topology_info["measured_bandwidth_gbps"] == 100.0
