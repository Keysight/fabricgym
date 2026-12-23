"""Shared deployed-topology fixtures for the methodologies unit tests."""

from fabricgym._domain.fabric.deployed import (
    DeployedInterface,
    DeployedLink,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole


def _node(
    name: str, role: NodeRole, tier: int, interfaces: list[DeployedInterface]
) -> DeployedNode:
    return DeployedNode(
        name=name,
        role=role,
        tier=tier,
        profile="linux" if role == NodeRole.HOST else "frr",
        kind="linux" if role == NodeRole.HOST else "frr",
        nos_version="1",
        control_address=f"clab-t-{name}",
        interfaces=interfaces,
        executor=ExecutorConfig.model_validate(
            {"type": "docker", "container_id": f"clab-t-{name}"}
        ),
    )


def _iface(name: str, peer: str, peer_port: str) -> DeployedInterface:
    return DeployedInterface(name=name, peer=peer, peer_port=peer_port)


def deployed_two_hosts() -> DeployedTopology:
    """Hosts h1, h2 under leaf l1, which uplinks to spine s1 (one leaf-spine link)."""
    nodes = [
        _node("h1", NodeRole.HOST, 0, [_iface("eth1", "l1", "eth1")]),
        _node("h2", NodeRole.HOST, 0, [_iface("eth1", "l1", "eth2")]),
        _node(
            "l1",
            NodeRole.LEAF,
            1,
            [
                _iface("eth1", "h1", "eth1"),
                _iface("eth2", "h2", "eth1"),
                _iface("eth3", "s1", "eth1"),
            ],
        ),
        _node("s1", NodeRole.SPINE, 2, [_iface("eth1", "l1", "eth3")]),
    ]
    links = [
        DeployedLink(src_node="h1", src_port="eth1", dst_node="l1", dst_port="eth1"),
        DeployedLink(src_node="h2", src_port="eth1", dst_node="l1", dst_port="eth2"),
        DeployedLink(src_node="l1", src_port="eth3", dst_node="s1", dst_port="eth1"),
    ]
    return DeployedTopology(
        name="t",
        state=DeploymentState.DEPLOYED,
        platform="containerlab",
        nodes=nodes,
        links=links,
    )
