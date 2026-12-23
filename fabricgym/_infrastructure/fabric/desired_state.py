"""Render BoundTopology + AddressPlan into per-node NodeDesiredState.

The single generator both convergence policies consume (docs/site/contributing/design/desired-state-deploy.md#desired-state-model). Replaces the raw
CLI command templates for sonic/linux kinds on the physical deploy path;
containerlab and nxos startup-config rendering are unchanged.
"""

from __future__ import annotations

import re

from fabricgym._domain.fabric.bound import BoundNode, BoundTopology
from fabricgym._domain.fabric.desired import (
    DesiredBundle,
    DesiredCounterPoll,
    DesiredInterface,
    DesiredQos,
    DesiredSvi,
    DesiredVlanMember,
    NodeDesiredState,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.fabric.addressing import AddressPlan
from fabricgym._infrastructure.fabric.nos_adapter import get_adapter
from fabricgym._infrastructure.fabric.nos_registry import capabilities_for_kind

DEFAULT_QOS_SPEED_MBPS = 100000


def build_desired_states(bound: BoundTopology, plan: AddressPlan) -> dict[str, NodeDesiredState]:
    node_map = {n.name: n for n in bound.nodes}
    states: dict[str, NodeDesiredState] = {}
    for node in bound.nodes:
        if not capabilities_for_kind(node.kind).desired_state:
            continue
        states[node.name] = _build_node(node, node_map, plan)
    return states


def port_number(name: str) -> int:
    """Trailing integer of an interface name (``Ethernet40`` gives 40); 0 if none.

    Used to order ports numerically and to derive bundle names from their
    lowest member.

    Args:
        name: An interface name.

    Returns:
        The trailing integer, or 0 when the name has none.

    Since: v1.0.0
    """
    match = re.search(r"(\d+)$", name)
    return int(match.group(1)) if match else 0


def sort_ports(names: list[str]) -> list[str]:
    """Interface names in numeric order of their trailing integer, ties by name.

    Plain string order would put ``Ethernet10`` before ``Ethernet2``.

    Args:
        names: Interface names.

    Returns:
        A new list in numeric order.

    Since: v1.0.0
    """
    return sorted(names, key=lambda n: (port_number(n), n))


def _wanted_vlan_ports(node: BoundNode, node_map: dict[str, BoundNode]) -> list[tuple[str, str]]:
    """(interface name, peer name) of each interface that is a VLAN member
    candidate on this node; empty without an l2 block."""
    if node.l2 is None:
        return []
    wanted: list[tuple[str, str]] = []
    for iface in node.interfaces:
        peer = node_map.get(iface.peer)
        peer_is_host = peer is not None and peer.role == NodeRole.HOST
        if (
            node.l2.member_links == "all"
            or (node.l2.member_links == "host" and peer_is_host)
            or (node.l2.member_links == "fabric" and not peer_is_host)
        ):
            wanted.append((iface.name, iface.peer))
    return wanted


def bundle_groups(node: BoundNode, node_map: dict[str, BoundNode]) -> dict[str, list[str]]:
    """Bundle groups of one node: peer name -> member interfaces (numeric
    order). Wanted VLAN-member interfaces to the same non-host peer group
    when there are at least two of them."""
    by_peer: dict[str, list[str]] = {}
    for name, peer_name in _wanted_vlan_ports(node, node_map):
        peer = node_map.get(peer_name)
        if peer is not None and peer.role == NodeRole.HOST:
            continue
        by_peer.setdefault(peer_name, []).append(name)
    return {p: sort_ports(m) for p, m in by_peer.items() if len(m) >= 2}


def _build_node(
    node: BoundNode, node_map: dict[str, BoundNode], plan: AddressPlan
) -> NodeDesiredState:
    mtu = node.defaults.get("mtu")
    interfaces = [
        DesiredInterface(
            name=iface.name,
            mtu=int(mtu) if mtu is not None else None,
            admin_up=True,
            ip=plan.get_ip(node.name, iface.name),
            prefix_len=plan.get_prefix_len(node.name, iface.name),
        )
        for iface in node.interfaces
    ]

    vlans: list[int] = []
    members: list[DesiredVlanMember] = []
    svis: list[DesiredSvi] = []
    bundles: list[DesiredBundle] = []
    if node.l2 is not None:
        if node.l2.vlan is None:
            raise ValueError(f"{node.name}: bound l2 block has no vlan; rebuild the bound topology")
        vlans.append(node.l2.vlan)
        groups = bundle_groups(node, node_map)
        bundled = {m for ms in groups.values() for m in ms}
        iface_mtu = {i.name: i.mtu for i in interfaces}
        for name, _peer in _wanted_vlan_ports(node, node_map):
            if name not in bundled:
                members.append(
                    DesiredVlanMember(vlan=node.l2.vlan, port=name, tagged=bool(node.l2.tagged))
                )
        # Members of one bundle share the node's default MTU; if they ever
        # differ, the lowest-numbered member's MTU wins.
        for _peer_name, ms in sorted(groups.items(), key=lambda kv: port_number(kv[1][0])):
            # Only nodes that have bundles ask the driver to name one.
            driver = get_adapter(node.kind)
            bundle = DesiredBundle(
                name=driver.bundle_name(ms), members=ms, mtu=iface_mtu.get(ms[0])
            )
            bundles.append(bundle)
            members.append(
                DesiredVlanMember(vlan=node.l2.vlan, port=bundle.name, tagged=bool(node.l2.tagged))
            )
        if node.l2.svi_ip is not None:
            ip_part, _, prefix_str = node.l2.svi_ip.partition("/")
            if not prefix_str:
                raise ValueError(f"l2.svi_ip must be CIDR (got {node.l2.svi_ip!r} on {node.name})")
            svis.append(DesiredSvi(vlan=node.l2.vlan, ip=ip_part, prefix_len=int(prefix_str)))

    qos: DesiredQos | None = None
    if node.qos is not None:
        speed = node.defaults.get("qos_speed_mbps", DEFAULT_QOS_SPEED_MBPS)
        qos = DesiredQos(
            profile=node.qos,
            ports=[i.name for i in node.interfaces],
            speed_mbps=int(speed),
        )

    counter_poll = (
        DesiredCounterPoll(**node.counter_poll.model_dump())
        if node.counter_poll is not None
        else None
    )

    return NodeDesiredState(
        node=node.name,
        kind=node.kind,
        interfaces=interfaces,
        vlans=vlans,
        vlan_members=members,
        svis=svis,
        bundles=bundles,
        qos=qos,
        counter_poll=counter_poll,
    )
