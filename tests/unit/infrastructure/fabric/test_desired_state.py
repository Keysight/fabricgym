import pytest

from fabricgym._domain.fabric.bound import BoundInterface, BoundNode, BoundTopology
from fabricgym._domain.fabric.desired import DesiredBundle
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.spec import L2Config
from fabricgym._infrastructure.fabric.addressing import AddressPlan
from fabricgym._infrastructure.fabric.desired_state import (
    build_desired_states,
)

pytestmark = pytest.mark.unit


def _bound() -> BoundTopology:
    leaf = BoundNode(
        name="leaf1",
        role=NodeRole.LEAF,
        tier=1,
        profile="sonic-leaf",
        kind="sonic",
        nos_version="202012",
        defaults={"mtu": 9100},
        qos="roce-lossless",
        l2=L2Config(vlan=3, member_links="host", svi_ip="192.168.3.1/24"),
        interfaces=[
            BoundInterface(name="Ethernet0", port_index=1, peer="host1", peer_port="eth1"),
            BoundInterface(name="Ethernet4", port_index=2, peer="spine1", peer_port="Ethernet0"),
        ],
    )
    host = BoundNode(
        name="host1",
        role=NodeRole.HOST,
        tier=0,
        profile="netshoot-host",
        kind="linux",
        nos_version="",
        defaults={"mtu": 9100},
        interfaces=[BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="Ethernet0")],
    )
    chassis = BoundNode(
        name="chassis1",
        role=NodeRole.HOST,
        tier=0,
        profile="keysight-aresone-host",
        kind="ixos",
        nos_version="",
        interfaces=[],
    )
    return BoundTopology(
        name="t",
        template="flat",
        params={},
        platform="physical-l2",
        nodes=[leaf, host, chassis],
        links=[],
    )


def test_ixos_nodes_excluded() -> None:
    states = build_desired_states(_bound(), AddressPlan())
    assert set(states) == {"leaf1", "host1"}


def test_l2_intent_expanded() -> None:
    leaf = build_desired_states(_bound(), AddressPlan())["leaf1"]
    assert leaf.vlans == [3]
    # member_links: host -> only the host-facing port joins the VLAN
    assert [(m.vlan, m.port, m.tagged) for m in leaf.vlan_members] == [(3, "Ethernet0", False)]
    assert [(s.vlan, s.ip, s.prefix_len) for s in leaf.svis] == [(3, "192.168.3.1", 24)]


def test_interfaces_carry_mtu_and_plan_ips() -> None:
    plan = AddressPlan()
    plan.set_ip("leaf1", "Ethernet4", "10.0.0.0", 31)
    leaf = build_desired_states(_bound(), plan)["leaf1"]
    eth4 = next(i for i in leaf.interfaces if i.name == "Ethernet4")
    assert (eth4.ip, eth4.prefix_len, eth4.mtu) == ("10.0.0.0", 31, 9100)
    eth0 = next(i for i in leaf.interfaces if i.name == "Ethernet0")
    assert eth0.ip is None  # source:none L2 lab -> no plan entry -> no ip desired


def test_qos_resolved_with_default_speed() -> None:
    leaf = build_desired_states(_bound(), AddressPlan())["leaf1"]
    assert leaf.qos is not None
    assert leaf.qos.profile == "roce-lossless"
    assert leaf.qos.ports == ["Ethernet0", "Ethernet4"]
    assert leaf.qos.speed_mbps == 100000


def _bundle_topology(uplinks: list[str], hosts: list[str], l2: L2Config | None) -> BoundTopology:
    ifaces = [
        BoundInterface(name=n, port_index=i, peer="spine1", peer_port=f"Ethernet{i}")
        for i, n in enumerate(uplinks)
    ] + [
        BoundInterface(name=n, port_index=100 + i, peer=f"host{i + 1}", peer_port="eth1")
        for i, n in enumerate(hosts)
    ]
    leaf = BoundNode(
        name="leaf1",
        role=NodeRole.LEAF,
        tier=1,
        profile="sonic-leaf",
        kind="sonic",
        nos_version="202012",
        defaults={"mtu": 9100},
        l2=l2,
        interfaces=ifaces,
    )
    spine = BoundNode(
        name="spine1",
        role=NodeRole.SPINE,
        tier=2,
        profile="sonic-spine",
        kind="sonic",
        nos_version="202012",
        defaults={"mtu": 9100},
        interfaces=[],
    )
    host_nodes = [
        BoundNode(
            name=f"host{i + 1}",
            role=NodeRole.HOST,
            tier=0,
            profile="netshoot-host",
            kind="linux",
            nos_version="",
            interfaces=[],
        )
        for i in range(len(hosts))
    ]
    return BoundTopology(
        name="t",
        template="flat",
        params={},
        platform="physical-l2",
        nodes=[leaf, spine, *host_nodes],
        links=[],
    )


def test_parallel_vlan_links_to_one_switch_form_a_bundle() -> None:
    bound = _bundle_topology(
        ["Ethernet44", "Ethernet40"], ["Ethernet0"], L2Config(vlan=3, member_links="all")
    )
    leaf = build_desired_states(bound, AddressPlan())["leaf1"]
    assert leaf.bundles == [
        DesiredBundle(name="PortChannel40", members=["Ethernet40", "Ethernet44"], mtu=9100)
    ]
    assert {m.port for m in leaf.vlan_members} == {"PortChannel40", "Ethernet0"}
    assert {i.name for i in leaf.interfaces} >= {"Ethernet40", "Ethernet44"}


def test_bundle_members_sort_numerically() -> None:
    bound = _bundle_topology(
        ["Ethernet40", "Ethernet8"], [], L2Config(vlan=3, member_links="fabric")
    )
    leaf = build_desired_states(bound, AddressPlan())["leaf1"]
    assert leaf.bundles[0].members == ["Ethernet8", "Ethernet40"]
    assert leaf.bundles[0].name == "PortChannel8"


def test_single_link_and_host_links_never_bundle() -> None:
    bound = _bundle_topology(
        ["Ethernet40"], ["Ethernet0", "Ethernet4"], L2Config(vlan=3, member_links="all")
    )
    leaf = build_desired_states(bound, AddressPlan())["leaf1"]
    assert leaf.bundles == []


def test_no_l2_block_means_no_bundles() -> None:
    bound = _bundle_topology(["Ethernet40", "Ethernet44"], [], None)
    leaf = build_desired_states(bound, AddressPlan())["leaf1"]
    assert leaf.bundles == []


def test_desired_state_carries_counter_poll() -> None:
    from fabricgym._domain.fabric.spec import CounterPollConfig

    bound = _bound()
    nodes = [
        n.model_copy(update={"counter_poll": CounterPollConfig(port_ms=100)})
        if n.name == "leaf1"
        else n
        for n in bound.nodes
    ]
    bound = bound.model_copy(update={"nodes": nodes})
    leaf = build_desired_states(bound, AddressPlan())["leaf1"]
    assert leaf.counter_poll is not None
    assert leaf.counter_poll.port_ms == 100
    assert leaf.counter_poll.queue_watermark_ms is None
    assert leaf.counter_poll.pg_watermark_ms is None


def test_desired_state_without_counter_poll_has_none() -> None:
    assert build_desired_states(_bound(), AddressPlan())["leaf1"].counter_poll is None
