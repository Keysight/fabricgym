"""The L3-addressing pre-flight gate for IP-based workloads.

Unmanaged interfaces (`source: none` platforms) omit `ip`/`prefix_len`
entirely rather than writing an empty-string sentinel — the model now
rejects `ip: ''` outright. The gate keys on `DeployedInterface.has_l3()`.
"""

from __future__ import annotations

import pytest
import typer

from fabricgym._cli.run_execution import validate_l3_addressing
from fabricgym._domain.fabric.deployed import (
    DeployedInterface,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.workloads.registry import WorkloadDefinition


def _workload_def(requires_l3):
    return WorkloadDefinition(
        vendor="vendor",
        name="fake",
        description="L3-gate test workload",
        provides=[],
        params=[],
        runner_factory=lambda ctx: None,
        requires_l3_addressing=requires_l3,
    )


def _topology(ip: str | None):
    prefix_len = None if ip is None else 24
    iface = DeployedInterface(
        name="Ethernet0", ip=ip, prefix_len=prefix_len, peer="host1", peer_port="eth1"
    )
    node = DeployedNode(
        name="leaf1",
        role=NodeRole.LEAF,
        tier=0,
        profile="sonic-leaf",
        kind="sonic",
        nos_version="202012",
        fabric_ip=ip,
        control_address="leaf-a.example.com",
        interfaces=[iface],
        executor=ExecutorConfig(type="ssh"),
    )
    return DeployedTopology(
        name="l3-gate-test",
        state=DeploymentState.DEPLOYED,
        platform="physical-l2",
        nodes=[node],
        links=[],
    )


def test_unmanaged_none_ip_blocks_l3_workload():
    """Unmanaged interfaces omit ip/prefix_len entirely — the gate keys on
    has_l3(), not on empty-string sentinels (which the model now rejects)."""
    with pytest.raises(typer.BadParameter, match="requires L3 addressing"):
        validate_l3_addressing(_topology(ip=None), _workload_def(requires_l3=True), "fake")


def test_addressed_topology_passes_l3_gate():
    validate_l3_addressing(_topology(ip="10.0.0.1"), _workload_def(requires_l3=True), "fake")


def test_non_l3_workload_skips_gate():
    validate_l3_addressing(_topology(ip=None), _workload_def(requires_l3=False), "fake")
