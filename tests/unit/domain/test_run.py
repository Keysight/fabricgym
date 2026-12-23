"""Unit tests for Run domain model."""

import pytest
from pydantic import ValidationError

from fabricgym._domain.run import Run, RunStatus


class TestRunValidation:
    """Test Pydantic validation on Run model."""

    def test_name_cannot_contain_spaces(self, minimal_topology, traffic_workload):
        """Test that experiment name with spaces is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            Run(
                name="has spaces",  # Invalid
                topology=minimal_topology,
                workload=traffic_workload,
            )

        assert "space" in str(exc_info.value).lower()

    def test_name_accepts_underscores_and_hyphens(self, minimal_topology, traffic_workload):
        """Test that underscores and hyphens are allowed in name."""
        # These should not raise
        underscored = Run(
            name="run_baseline",
            topology=minimal_topology,
            workload=traffic_workload,
        )
        assert underscored.name == "run_baseline"

        hyphenated = Run(
            name="run-baseline",
            topology=minimal_topology,
            workload=traffic_workload,
        )
        assert hyphenated.name == "run-baseline"

    def test_git_sha_validation(self, minimal_topology, traffic_workload):
        """Test Git SHA format validation."""
        exp = Run(
            name="test",
            topology=minimal_topology,
            workload=traffic_workload,
            git_sha="abc1234",  # Valid 7-char SHA
        )
        assert exp.git_sha == "abc1234"

        with pytest.raises(ValidationError):
            Run(
                name="test",
                topology=minimal_topology,
                workload=traffic_workload,
                git_sha="invalid!",  # Invalid - non-hex
            )


class TestRunLifecycle:
    """Test run lifecycle and state management."""

    def test_default_status_is_created(self, minimal_topology, traffic_workload):
        """Test that new experiments start in CREATED status."""
        exp = Run(
            name="test",
            topology=minimal_topology,
            workload=traffic_workload,
        )

        assert exp.status == RunStatus.CREATED

    def test_timestamps_auto_populated(self, minimal_topology, traffic_workload):
        """Test that created_at is automatically set."""
        exp = Run(
            name="test",
            topology=minimal_topology,
            workload=traffic_workload,
        )

        assert exp.created_at is not None
        assert exp.started_at is None
        assert exp.completed_at is None


class TestRunTags:
    """Test experiment tagging functionality."""

    def test_tags_default_empty(self, minimal_topology, traffic_workload):
        """Test that tags default to empty dict."""
        exp = Run(
            name="test",
            topology=minimal_topology,
            workload=traffic_workload,
        )
        assert exp.tags == {}

    def test_tags_string_values(self, minimal_topology, traffic_workload):
        """Test tags with string values."""
        exp = Run(
            name="test",
            topology=minimal_topology,
            workload=traffic_workload,
            tags={"run": "baseline", "optimizer": "sgd"},
        )
        assert exp.tags["run"] == "baseline"
        assert exp.tags["optimizer"] == "sgd"

    def test_tags_numeric_values(self, minimal_topology, traffic_workload):
        """Test tags with numeric values."""
        exp = Run(
            name="test",
            topology=minimal_topology,
            workload=traffic_workload,
            tags={"learning_rate": 0.001, "batch_size": 128},
        )
        assert exp.tags["learning_rate"] == 0.001
        assert exp.tags["batch_size"] == 128

    def test_tags_boolean_values(self, minimal_topology, traffic_workload):
        """Test tags with boolean values."""
        exp = Run(
            name="test",
            topology=minimal_topology,
            workload=traffic_workload,
            tags={"use_gpu": True, "debug": False},
        )
        assert exp.tags["use_gpu"] is True
        assert exp.tags["debug"] is False

    def test_tags_mixed_types(self, minimal_topology, traffic_workload):
        """Test tags with mixed value types."""
        exp = Run(
            name="test",
            topology=minimal_topology,
            workload=traffic_workload,
            tags={"run": "baseline", "lr": 0.001, "epochs": 100, "distributed": True},
        )
        assert exp.tags["run"] == "baseline"
        assert exp.tags["lr"] == 0.001
        assert exp.tags["epochs"] == 100
        assert exp.tags["distributed"] is True


class TestZeroEndpointWorkloadValidation:
    """A callback workload must validate against a DUT-only (hostless) topology."""

    @staticmethod
    def _hostless_topology():
        from fabricgym._domain.fabric.deployed import (
            DeployedNode,
            DeployedTopology,
            DeploymentState,
            ExecutorConfig,
        )
        from fabricgym._domain.fabric.graph import NodeRole

        node = DeployedNode(
            name="leaf1",
            role=NodeRole.LEAF,
            tier=0,
            profile="adhoc",
            kind="sonic",
            nos_version="unknown",
            control_address="192.0.2.1",
            interfaces=[],
            executor=ExecutorConfig(type="ssh", host="192.0.2.1", interface="eth0"),
        )
        return DeployedTopology(
            name="dut-only",
            state=DeploymentState.DEPLOYED,
            platform="physical",
            nodes=[node],
            links=[],
        )

    def test_callback_workload_validates_on_hostless_topology(self):
        from fabricgym._domain.run import Run
        from fabricgym._domain.workload import Workload
        from fabricgym._infrastructure.workloads.callback import (
            QUALIFIED_NAME,
            register_callback_definition,
        )

        register_callback_definition()
        experiment = Run(
            name="callback-hostless",
            topology=self._hostless_topology(),
            workload=Workload(kind=QUALIFIED_NAME, message_sizes_mb=[1.0]),
        )
        assert experiment.validate_ready() == []

    def test_endpoint_workloads_still_rejected_on_hostless_topology(self):
        import pytest

        from fabricgym._domain.run import Run
        from fabricgym._domain.workload import Workload

        # Unregistered kinds fall back to min_endpoints=2; the construction-time
        # validator still rejects a hostless topology for them.
        with pytest.raises(ValueError, match="requires 2 endpoints"):
            Run(
                name="iperf-hostless",
                topology=self._hostless_topology(),
                workload=Workload(kind="traffic", message_sizes_mb=[1.0]),
            )
