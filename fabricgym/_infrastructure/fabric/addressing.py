from __future__ import annotations

from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv4Network
from typing import Any, Literal

from fabricgym._domain.fabric.bound import BoundLink, BoundNode, BoundTopology
from fabricgym._domain.fabric.deployed import DeclaredAddressing, DeclaredLinkAddress, DeclaredSvi
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.platform import AddressingConfig


@dataclass
class AddressPlan:
    _interface_ips: dict[tuple[str, str], str] = field(default_factory=dict)
    _interface_prefixes: dict[tuple[str, str], int] = field(default_factory=dict)
    _fabric_ips: dict[str, str] = field(default_factory=dict)

    def set_ip(self, node: str, iface: str, ip: str, prefix_len: int) -> None:
        self._interface_ips[(node, iface)] = ip
        self._interface_prefixes[(node, iface)] = prefix_len

    def set_fabric_ip(self, node: str, ip: str) -> None:
        self._fabric_ips[node] = ip

    def get_ip(self, node: str, iface: str) -> str | None:
        return self._interface_ips.get((node, iface))

    def get_prefix_len(self, node: str, iface: str) -> int | None:
        return self._interface_prefixes.get((node, iface))

    def fabric_ip(self, node: str) -> str | None:
        return self._fabric_ips.get(node)

    def all_interface_ips(self) -> list[str]:
        return list(self._interface_ips.values())


class AddressAllocator:
    def __init__(self, config: AddressingConfig) -> None:
        self._config = config

    def allocate(
        self,
        topo: BoundTopology,
        overrides: dict[str, dict[str, Any]] | None = None,
    ) -> AddressPlan:
        plan = AddressPlan()
        node_map = {n.name: n for n in topo.nodes}
        excluded_ips: set[IPv4Address] = set()

        # --- Phase 0: Pre-seed from overrides ---
        if overrides:
            for node_name, node_overrides in overrides.items():
                if "fabric_ip" in node_overrides:
                    ip_str = str(node_overrides["fabric_ip"])
                    plan.set_fabric_ip(node_name, ip_str)
                    excluded_ips.add(IPv4Address(ip_str))
                if "interfaces" in node_overrides:
                    ifaces = node_overrides["interfaces"]
                    if isinstance(ifaces, dict):
                        for iface_name, cidr in ifaces.items():
                            cidr_str = str(cidr)
                            if "/" in cidr_str:
                                ip_part, prefix_str = cidr_str.rsplit("/", 1)
                                prefix_len = int(prefix_str)
                            else:
                                ip_part = cidr_str
                                prefix_len = self._config.fabric_prefix
                            plan.set_ip(node_name, iface_name, ip_part, prefix_len)
                            excluded_ips.add(IPv4Address(ip_part))

        # --- Phase 1: Fabric link IPs (/31) ---
        fabric_net = IPv4Network(self._config.fabric_base)
        fabric_subnet_iter = fabric_net.subnets(new_prefix=self._config.fabric_prefix)
        fabric_links = [lk for lk in topo.links if not self._is_host_link(lk, node_map)]
        for lk in fabric_links:
            src_has = plan.get_ip(lk.src_node, lk.src_port) is not None
            dst_has = plan.get_ip(lk.dst_node, lk.dst_port) is not None
            if src_has and dst_has:
                continue
            # Find next subnet that doesn't collide with excluded IPs
            link_hosts: list[IPv4Address] = []
            for subnet in fabric_subnet_iter:
                candidates: list[IPv4Address] = (
                    list(subnet.hosts())
                    if self._config.fabric_prefix < 31
                    else [subnet.network_address, IPv4Address(int(subnet.network_address) + 1)]
                )
                if any(ip in excluded_ips for ip in candidates):
                    continue
                link_hosts = candidates
                break
            if not link_hosts:
                raise ValueError(
                    f"Address space exhausted: could not allocate fabric subnet for "
                    f"{lk.src_node}:{lk.src_port} -- {lk.dst_node}:{lk.dst_port} "
                    f"(fabric_base={self._config.fabric_base}, "
                    f"fabric_prefix=/{self._config.fabric_prefix})"
                )
            if not src_has:
                plan.set_ip(
                    lk.src_node, lk.src_port, str(link_hosts[0]), self._config.fabric_prefix
                )
            if not dst_has:
                plan.set_ip(
                    lk.dst_node, lk.dst_port, str(link_hosts[1]), self._config.fabric_prefix
                )

        # --- Phase 2: Host link IPs (per-link subnet from host_base) ---
        # Each host-involved link gets its own subnet sized by host_prefix.
        # Handles both host-to-leaf and host-to-host (point-to-point) links.
        host_net = IPv4Network(self._config.host_base)
        host_prefix = self._config.host_prefix
        host_subnet_iter = host_net.subnets(new_prefix=host_prefix)
        host_links = [lk for lk in topo.links if self._is_host_link(lk, node_map)]
        for lk in host_links:
            src_is_host = node_map[lk.src_node].role == NodeRole.HOST
            dst_is_host = node_map[lk.dst_node].role == NodeRole.HOST
            both_hosts = src_is_host and dst_is_host

            if both_hosts:
                # Point-to-point: symmetric — both sides are peers
                side_a, port_a = lk.src_node, lk.src_port
                side_b, port_b = lk.dst_node, lk.dst_port
            else:
                # Host-to-leaf: first IP to leaf, second to host
                side_a, port_a = self._leaf_side(lk, node_map)
                side_b, port_b = self._host_side(lk, node_map)

            a_has = plan.get_ip(side_a, port_a) is not None
            b_has = plan.get_ip(side_b, port_b) is not None
            if a_has and b_has:
                # Already addressed (an override, or a bound build stamped): a
                # host still takes its fabric_ip from this link.
                self._seed_host_fabric_ip(plan, node_map, [(side_a, port_a), (side_b, port_b)])
                continue
            host_link_ips: list[IPv4Address] = []
            for subnet in host_subnet_iter:
                host_candidates: list[IPv4Address] = (
                    list(subnet.hosts())
                    if host_prefix < 31
                    else [subnet.network_address, IPv4Address(int(subnet.network_address) + 1)]
                )
                if any(ip in excluded_ips for ip in host_candidates):
                    continue
                host_link_ips = host_candidates
                break
            if not host_link_ips:
                raise ValueError(
                    f"Address space exhausted: could not allocate host subnet for "
                    f"{lk.src_node}:{lk.src_port} -- {lk.dst_node}:{lk.dst_port} "
                    f"(host_base={self._config.host_base}, host_prefix=/{host_prefix})"
                )
            if not a_has:
                plan.set_ip(side_a, port_a, str(host_link_ips[0]), host_prefix)
            if not b_has:
                plan.set_ip(side_b, port_b, str(host_link_ips[1]), host_prefix)
            self._seed_host_fabric_ip(plan, node_map, [(side_a, port_a), (side_b, port_b)])

        # --- Phase 3: Non-host fabric_ip from the first interface ---
        for node in topo.nodes:
            if node.role != NodeRole.HOST and node.interfaces:
                first_ip = plan.get_ip(node.name, node.interfaces[0].name)
                if first_ip and plan.fabric_ip(node.name) is None:
                    plan.set_fabric_ip(node.name, first_ip)

        return plan

    @staticmethod
    def _seed_host_fabric_ip(
        plan: AddressPlan, node_map: dict[str, BoundNode], sides: list[tuple[str, str]]
    ) -> None:
        """Give each host side without a fabric_ip the address of this link's port."""
        for side, port in sides:
            if node_map[side].role == NodeRole.HOST and plan.fabric_ip(side) is None:
                plan.set_fabric_ip(side, str(plan.get_ip(side, port)))

    @staticmethod
    def _is_host_link(lk: BoundLink, node_map: dict[str, BoundNode]) -> bool:
        src = node_map.get(lk.src_node)
        dst = node_map.get(lk.dst_node)
        return (src is not None and src.role == NodeRole.HOST) or (
            dst is not None and dst.role == NodeRole.HOST
        )

    @staticmethod
    def _get_host_groups(topo: BoundTopology) -> dict[str, list[str]]:
        groups: dict[str, list[str]] = {}
        for node in topo.nodes:
            if node.role == NodeRole.HOST and node.group:
                groups.setdefault(node.group, []).append(node.name)
        return groups

    @staticmethod
    def _link_in_group(lk: BoundLink, group_name: str, node_map: dict[str, BoundNode]) -> bool:
        for name in [lk.src_node, lk.dst_node]:
            node = node_map.get(name)
            if node and node.role == NodeRole.HOST and node.group == group_name:
                return True
        return False

    @staticmethod
    def _host_side(lk: BoundLink, node_map: dict[str, BoundNode]) -> tuple[str, str]:
        if node_map[lk.src_node].role == NodeRole.HOST:
            return lk.src_node, lk.src_port
        return lk.dst_node, lk.dst_port

    @staticmethod
    def _leaf_side(lk: BoundLink, node_map: dict[str, BoundNode]) -> tuple[str, str]:
        if node_map[lk.src_node].role != NodeRole.HOST:
            return lk.src_node, lk.src_port
        return lk.dst_node, lk.dst_port


def effective_addressing_source(
    bound: BoundTopology, platform: AddressingConfig
) -> Literal["allocate", "adopt", "none"]:
    """The addressing source a deploy acts on.

    Build resolves the site's `addressing.mode` over the platform's `source`
    and records it as `bound.addressing_source`; deploy uses the recorded
    value so it acts on the source the bound was built with, falling back to
    the platform's when the bound records none. Never raises: deploy does not
    allocate, so it needs no pools.
    """
    return bound.addressing_source or platform.source


def address_plan_from_bound(bound: BoundTopology) -> AddressPlan:
    """Construct an AddressPlan from L3 fields embedded in a bound topology.

    This is the deploy plan on `allocate` and `adopt` (the allocator runs
    only at build) and the drift-check plan. See
    docs/site/contributing/design/addressing.md#allocator-scope.

    Mirrors the allocator's per-node fabric_ip seeding for non-host nodes
    (first interface IP) so that downstream consumers — `_build_deployed_nodes`,
    cross-leaf connectivity checks, etc. — see populated `fabric_ip` values
    on the short-circuit path, matching the full-apply path's behavior.
    """
    plan = AddressPlan()
    for node in bound.nodes:
        for iface in node.interfaces:
            if iface.ip and iface.prefix_len is not None:
                plan.set_ip(node.name, iface.name, iface.ip, iface.prefix_len)
        if node.role != NodeRole.HOST and node.interfaces:
            first_ip = plan.get_ip(node.name, node.interfaces[0].name)
            if first_ip and plan.fabric_ip(node.name) is None:
                plan.set_fabric_ip(node.name, first_ip)
        elif node.role == NodeRole.HOST:
            # A host's fabric IP is its first addressed interface's.
            for iface in node.interfaces:
                ip = plan.get_ip(node.name, iface.name)
                if ip:
                    plan.set_fabric_ip(node.name, ip)
                    break
    return plan


def declared_addressing_from_bound(bound: BoundTopology, source: str) -> DeclaredAddressing | None:
    """The DeclaredAddressing block for a deploy, or None.

    Only `source: none` platforms carry the block (elsewhere interface
    `ip:` fields are managed truth). Links come from bound interfaces that
    carry a declared IP (the data the empty address plan would otherwise
    drop); svis from every node's resolved l2 block with an svi_ip. The
    authored CIDR is split here — resolved artifacts carry ip + prefix_len.
    """
    if source != "none":
        return None
    links = [
        DeclaredLinkAddress(
            node=node.name, interface=iface.name, ip=iface.ip, prefix_len=iface.prefix_len
        )
        for node in bound.nodes
        for iface in node.interfaces
        if iface.ip is not None and iface.prefix_len is not None
    ]
    svis: list[DeclaredSvi] = []
    for node in bound.nodes:
        if node.l2 is None or node.l2.svi_ip is None:
            continue
        if node.l2.vlan is None:
            raise ValueError(
                f"{node.name}: l2 block has svi_ip but no vlan; rebuild the bound topology"
            )
        ip_part, _, prefix_str = node.l2.svi_ip.partition("/")
        svis.append(
            DeclaredSvi(
                node=node.name,
                vlan=node.l2.vlan,
                ip=ip_part,
                prefix_len=int(prefix_str),
                tagged=bool(node.l2.tagged),
            )
        )
    if not links and not svis:
        return None
    return DeclaredAddressing(links=links, svis=svis)
