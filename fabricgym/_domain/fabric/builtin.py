"""Topologies FabricGym generates rather than reads
(docs/site/contributing/design/fabric-model.md#localhost)."""

from __future__ import annotations

# The reserved names live in the config layer, which checks lab files for them.
from fabricgym._config.fabric_paths import (  # noqa: F401
    LOCALHOST,
    RESERVED_TOPOLOGY_NAMES,
    is_reserved,
)
from fabricgym._domain.fabric.deployed import (
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole


class ReservedNameError(ValueError):
    """A topology would be produced under a name reserved for a built-in."""


def localhost_topology() -> DeployedTopology:
    """One host at 127.0.0.1, no links, no credentials; its executor runs locally."""
    node = DeployedNode(
        name=LOCALHOST,
        role=NodeRole.HOST,
        tier=-1,
        profile="builtin",
        kind="linux",
        nos_version="unknown",
        control_address="127.0.0.1",
        interfaces=[],
        executor=ExecutorConfig.model_validate({"type": "ssh", "host": "127.0.0.1"}),
        telemetry=[],
    )
    return DeployedTopology(
        name=LOCALHOST,
        state=DeploymentState.DEPLOYED,
        platform="physical-l2",
        nodes=[node],
        links=[],
    )
