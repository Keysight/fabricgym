"""Unit tests for WorkloadEndpoint + endpoints()."""

from __future__ import annotations

import pytest

from fabricgym._domain.fabric.deployed import (
    DeployedInterface,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.workloads.endpoint import WorkloadEndpoint, endpoints


def _make_host(name: str, kind: str = "linux", control: str = "10.0.0.99") -> DeployedNode:
    return DeployedNode(
        name=name,
        role=NodeRole.HOST,
        tier=-1,
        profile="netshoot-host",
        kind=kind,
        nos_version="latest",
        fabric_ip="10.1.0.1",
        control_address=control,
        interfaces=[
            DeployedInterface(
                name="port1",
                ip="10.1.0.1",
                prefix_len=31,
                peer="leaf-a",
                peer_port="Ethernet0",
                peer_ip="10.1.0.0",
                l1_speed_mode="100g_pam4_rs_fec",
            )
        ],
        executor=ExecutorConfig(type="ssh", **{"host": control}),
    )


def _make_topology(*hosts: DeployedNode) -> DeployedTopology:
    return DeployedTopology(
        name="t",
        state=DeploymentState.DEPLOYED,
        platform="physical",
        nodes=list(hosts),
        links=[],
    )


def test_endpoints_emits_one_per_host_role_node():
    topo = _make_topology(_make_host("host1"), _make_host("host2", control="10.0.0.100"))
    eps = endpoints(topo)
    assert len(eps) == 2
    assert eps[0].name == "host1"
    assert eps[1].name == "host2"


def test_endpoint_fields_populated_from_first_interface():
    topo = _make_topology(_make_host("host1"))
    [ep] = endpoints(topo)
    assert isinstance(ep, WorkloadEndpoint)
    assert ep.kind == "linux"
    assert ep.control_address == "10.0.0.99"
    assert ep.fabric_ip == "10.1.0.1"
    assert ep.port_id == "port1"
    assert ep.peer_ip == "10.1.0.0"
    assert ep.l1_speed_mode == "100g_pam4_rs_fec"


def test_endpoints_skips_non_host_nodes():
    leaf = DeployedNode(
        name="leaf1",
        role=NodeRole.LEAF,
        tier=0,
        profile="sonic-leaf-frr",
        kind="sonic",
        nos_version="202012",
        fabric_ip=None,
        control_address="10.0.0.10",
        interfaces=[],
        executor=ExecutorConfig(type="ssh", **{"host": "10.0.0.10"}),
    )
    host = _make_host("host1")
    topo = _make_topology(leaf, host)
    eps = endpoints(topo)
    assert [e.name for e in eps] == ["host1"]


def test_endpoint_raises_on_host_with_no_interfaces():
    host = DeployedNode(
        name="host1",
        role=NodeRole.HOST,
        tier=-1,
        profile="x",
        kind="linux",
        nos_version="latest",
        fabric_ip="10.1.0.1",
        control_address="10.0.0.99",
        interfaces=[],
        executor=ExecutorConfig(type="ssh", **{"host": "10.0.0.99"}),
    )
    topo = _make_topology(host)
    with pytest.raises(ValueError, match="host1.*no interfaces"):
        endpoints(topo)
