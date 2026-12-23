"""Shared helpers for the gNMIc telemetry tests."""

from __future__ import annotations

from fabricgym._domain.fabric.deployed import DeployedNode, ExecutorConfig
from fabricgym._domain.fabric.graph import NodeRole


def make_node(
    name: str, kind: str, control_address: str, role: NodeRole = NodeRole.LEAF
) -> DeployedNode:
    return DeployedNode(
        name=name,
        role=role,
        tier=1,
        profile="test",
        kind=kind,
        nos_version="latest",
        fabric_ip="10.0.0.1",
        control_address=control_address,
        interfaces=[],
        executor=ExecutorConfig.model_validate({"type": "docker", "container_id": f"clab-{name}"}),
    )
