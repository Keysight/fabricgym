"""Shared helpers for the application-layer tests."""

from __future__ import annotations

from fabricgym._domain.fabric.deployed import (
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole


def minimal_deployed(name: str) -> DeployedTopology:
    """A one-leaf physical DeployedTopology named ``name`` (shared with other test modules)."""
    node = DeployedNode(
        name="leaf1",
        role=NodeRole.LEAF,
        tier=0,
        profile="adhoc",
        kind="sonic",
        nos_version="unknown",
        control_address="192.0.2.1",
        interfaces=[],
        executor=ExecutorConfig(  # type: ignore[call-arg]
            type="ssh", host="192.0.2.1", interface="eth0"
        ),
    )
    return DeployedTopology(
        name=name,
        state=DeploymentState.DEPLOYED,
        platform="physical",
        nodes=[node],
        links=[],
    )
