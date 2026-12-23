"""
Tests for pre-flight fabric configuration validation.
"""

import pytest

from fabricgym._domain.fabric.deployed import (
    DeployedInterface,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._validation.fabric import FabricValidator


@pytest.fixture
def validator():
    return FabricValidator()


def _make_node(name: str, role: NodeRole = NodeRole.HOST, tier: int = 0) -> DeployedNode:
    """Helper to create a DeployedNode for testing."""
    return DeployedNode(
        name=name,
        role=role,
        tier=tier,
        profile="linux",
        kind="linux",
        nos_version="latest",
        fabric_ip=f"10.0.0.{tier + 1}",
        control_address=f"172.20.0.{tier + 1}",
        interfaces=[
            DeployedInterface(
                name="eth1",
                ip=f"10.0.0.{tier + 1}",
                prefix_len=24,
                peer="spine1",
                peer_port="eth1",
            )
        ],
        executor=ExecutorConfig(type="docker", **{"container_id": f"clab-test-{name}"}),
    )


def _make_topology(
    name: str = "test-fabric",
    nodes: list[DeployedNode] | None = None,
) -> DeployedTopology:
    """Helper to create a DeployedTopology for testing."""
    if nodes is None:
        nodes = [
            _make_node("host1", NodeRole.HOST, tier=0),
            _make_node("host2", NodeRole.HOST, tier=0),
            _make_node("spine1", NodeRole.SPINE, tier=1),
        ]
    return DeployedTopology(
        name=name,
        state=DeploymentState.DEPLOYED,
        platform="containerlab",
        nodes=nodes,
        links=[],
    )


@pytest.fixture
def deployed_topology():
    """A basic DeployedTopology for testing."""
    return _make_topology()


class TestFabricValidatorMTU:
    """Tests for MTU consistency checks."""

    def test_mtu_check_returns_valid_with_warning(self, validator, deployed_topology):
        result = validator.check_mtu_consistency(deployed_topology)
        assert result.valid
        assert any("runtime discovery" in w for w in result.warnings)

    def test_mtu_check_records_not_implemented(self, validator, deployed_topology):
        """A5: stub must emit a CheckDetail with passed=False so inspectors see it."""
        result = validator.check_mtu_consistency(deployed_topology)
        assert len(result.checks) == 1
        assert result.checks[0].passed is False
        assert result.checks[0].severity == "warning"
        assert "NOT_IMPLEMENTED" in result.checks[0].name


class TestFabricValidatorLinkSpeeds:
    """Tests for link speed checks."""

    def test_link_speed_check_returns_valid_with_warning(self, validator, deployed_topology):
        result = validator.check_link_speeds(deployed_topology)
        assert result.valid
        assert any("runtime discovery" in w for w in result.warnings)

    def test_link_speed_check_records_not_implemented(self, validator, deployed_topology):
        result = validator.check_link_speeds(deployed_topology)
        assert result.checks[0].passed is False
        assert "NOT_IMPLEMENTED" in result.checks[0].name


class TestFabricValidatorPFC:
    """Tests for PFC configuration checks."""

    def test_pfc_check_returns_valid_with_warning(self, validator, deployed_topology):
        result = validator.check_pfc_configuration(deployed_topology)
        assert result.valid
        assert any("runtime discovery" in w for w in result.warnings)

    def test_pfc_check_records_not_implemented(self, validator, deployed_topology):
        result = validator.check_pfc_configuration(deployed_topology)
        assert result.checks[0].passed is False
        assert "NOT_IMPLEMENTED" in result.checks[0].name


class TestFabricValidatorFullValidation:
    """Tests for combined validation."""

    def test_full_validation_passes(self, validator, deployed_topology):
        result = validator.validate(deployed_topology)
        assert result.valid
        # Should have MTU and link speed warnings (no PFC since check_pfc=False)
        assert len(result.warnings) == 2

    def test_full_validation_with_pfc_check(self, validator, deployed_topology):
        result = validator.validate(deployed_topology, check_pfc=True)
        assert result.valid
        # Should have MTU, link speed, and PFC warnings
        assert len(result.warnings) == 3
        assert any("PFC" in w for w in result.warnings)

    def test_validate_single_node_topology(self, validator):
        topo = _make_topology(
            name="single-node",
            nodes=[_make_node("host1", NodeRole.HOST, tier=0)],
        )
        result = validator.validate(topo)
        assert result.valid
