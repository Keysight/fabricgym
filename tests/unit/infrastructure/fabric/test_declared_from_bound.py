"""declared_addressing_from_bound — bound declarations -> deployed block."""

import pytest

from fabricgym._domain.fabric.bound import BoundInterface, BoundNode, BoundTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.spec import L2Config
from fabricgym._infrastructure.fabric.addressing import declared_addressing_from_bound


def _iface(name, peer, peer_port, ip=None, prefix_len=None):
    return BoundInterface(
        name=name, port_index=1, peer=peer, peer_port=peer_port, ip=ip, prefix_len=prefix_len
    )


def _node(name, role, ifaces, l2=None):
    return BoundNode(
        name=name,
        role=role,
        tier=-1 if role == NodeRole.HOST else 0,
        profile="p",
        kind="ixos" if role == NodeRole.HOST else "sonic",
        nos_version="1",
        interfaces=ifaces,
        l2=l2,
    )


def _bound(*nodes):
    return BoundTopology(
        name="t", template="flat", params={}, platform="physical-l2", nodes=list(nodes), links=[]
    )


def test_links_and_svi_collected_and_cidr_split():
    bound = _bound(
        _node(
            "switch1",
            NodeRole.LEAF,
            [_iface("Ethernet64", "host1", "1.1")],
            l2=L2Config(vlan=3, svi_ip="192.168.3.1/24", tagged=False).resolved(),
        ),
        _node("host1", NodeRole.HOST, [_iface("1.1", "switch1", "Ethernet64", "192.168.3.2", 24)]),
    )
    block = declared_addressing_from_bound(bound, "none")
    assert block is not None
    assert block.link_for("host1", "1.1").ip == "192.168.3.2"
    assert block.link_for("switch1", "Ethernet64") is None  # unnumbered switch end
    (svi,) = block.svis
    assert (svi.node, svi.vlan, svi.ip, svi.prefix_len, svi.tagged) == (
        "switch1",
        3,
        "192.168.3.1",
        24,
        False,
    )


def test_none_when_nothing_declared():
    bound = _bound(_node("host1", NodeRole.HOST, [_iface("1.1", "switch1", "Ethernet64")]))
    assert declared_addressing_from_bound(bound, "none") is None


def test_none_on_managed_platforms():
    bound = _bound(
        _node("host1", NodeRole.HOST, [_iface("1.1", "switch1", "Ethernet64", "10.0.0.1", 31)])
    )
    assert declared_addressing_from_bound(bound, "allocate") is None
    assert declared_addressing_from_bound(bound, "adopt") is None


def test_svi_without_vlan_fails_loudly():
    bound = _bound(
        _node(
            "switch1",
            NodeRole.LEAF,
            [_iface("Ethernet64", "host1", "1.1")],
            l2=L2Config(svi_ip="192.168.3.1/24"),  # hand-edited bound: no vlan
        )
    )
    with pytest.raises(ValueError, match="vlan"):
        declared_addressing_from_bound(bound, "none")
