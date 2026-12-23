from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fabricgym._domain.fabric.match_result import MatchResult

from fabricgym._application.template_resolver import TemplateResolver
from fabricgym._domain.fabric.binding import RoleBinding
from fabricgym._domain.fabric.bound import BoundInterface, BoundLink, BoundNode, BoundTopology
from fabricgym._domain.fabric.errors import BindingError
from fabricgym._domain.fabric.graph import ExpandedGraph, GraphNode, NodeRole
from fabricgym._domain.fabric.inventory import PhysicalInventory
from fabricgym._domain.fabric.profile import DeviceProfile
from fabricgym._domain.fabric.templates.base import TopologyTemplate


class TopologyBuilder:
    def __init__(
        self,
        profiles: dict[str, DeviceProfile],
        binding: RoleBinding,
        platform: str,
        inventory: PhysicalInventory | None = None,
        binding_label: str | None = None,
        inventory_required: bool | None = None,
    ) -> None:
        """`inventory_required` says whether the platform's deployer runs on
        real devices (its `needs` has ``inventory``). Left out, it follows
        the deployer the platform name implies by default."""
        if inventory_required is None:
            from fabricgym._domain.fabric.platform import default_deployer_for
            from fabricgym._infrastructure.fabric.deployers import DEPLOYERS

            default = DEPLOYERS.get(default_deployer_for(platform))
            inventory_required = default is not None and "inventory" in default.needs
        self._inventory_required = inventory_required
        self._profiles = profiles
        self._binding = binding
        self._platform = platform
        self._inventory = inventory
        self._binding_label = binding_label
        self._resolver = TemplateResolver()

    def build(
        self,
        name: str,
        template: TopologyTemplate,
        params: dict[str, Any],
        template_name: str | None = None,
    ) -> BoundTopology:
        merged: dict[str, Any] = {**self._binding.template_params, **params}
        expand_kwargs = {k: int(v) if isinstance(v, str) else v for k, v in merged.items()}
        graph = template.expand(**expand_kwargs)

        match = self._maybe_run_matcher(graph)

        graph_node_map = {n.name: n for n in graph.nodes}
        node_profiles = self._build_node_profiles(graph)
        nodes = self._bind_nodes(graph, graph_node_map, node_profiles, match)
        links = self._bind_links(graph, nodes)

        for node in nodes:
            for cmd in node.global_config:
                self._resolver.validate_unresolved(cmd)
            for cmds in node.interface_config.values():
                for cmd in cmds:
                    self._resolver.validate_unresolved(cmd)
            if node.startup_config_template:
                self._resolver.validate_unresolved(node.startup_config_template)

        return BoundTopology(
            name=name,
            # The registry name; the class-name label is only for callers without one.
            template=template_name or type(template).__name__.lower().replace("template", ""),
            params=params,
            platform=self._platform,
            binding=self._binding_label,
            nodes=nodes,
            links=links,
        )

    def _maybe_run_matcher(self, graph: ExpandedGraph) -> MatchResult | None:
        # A platform whose deployer runs on real devices routes through the
        # inventory matcher; the others don't.
        if not self._inventory_required:
            if self._inventory is not None:
                raise ValueError(
                    f"Inventory passed for non-physical platform '{self._platform}'; "
                    "inventories apply only to physical platforms (drop the site file's "
                    "inventory: section or set where: physical)."
                )
            return None
        if self._inventory is None:
            raise ValueError(
                f"Platform '{self._platform}' requires an inventory. "
                "Physical platform requires an inventory: add an inventory: section to the "
                "site file, or pass inventory= to TopologyBuilder."
            )
        from fabricgym._infrastructure.fabric.inventory_matcher import InventoryMatcher

        return InventoryMatcher(self._binding, self._inventory).match(graph)

    def _build_node_profiles(self, graph: ExpandedGraph) -> dict[str, DeviceProfile]:
        node_profiles: dict[str, DeviceProfile] = {}
        for gn in graph.nodes:
            pname = self._binding.profile_for(gn.name, gn.role)
            if pname in self._profiles:
                node_profiles[gn.name] = self._profiles[pname]
        return node_profiles

    def _bind_nodes(
        self,
        graph: ExpandedGraph,
        graph_node_map: dict[str, GraphNode],
        node_profiles: dict[str, DeviceProfile],
        match: MatchResult | None,
    ) -> list[BoundNode]:
        bound_nodes: list[BoundNode] = []
        for node in graph.nodes:
            profile_name, overrides = self._binding.profile_and_overrides_for(node.name, node.role)
            config_mode, config_source = self._binding.config_for(node.name)
            qos = self._binding.qos_for(node.name, node.role)
            l2 = self._binding.l2_for(node.name, node.role)
            counter_poll = self._binding.counter_poll_for(node.name, node.role)
            if profile_name not in self._profiles:
                raise BindingError(
                    f"Profile '{profile_name}' not found. Available: {sorted(self._profiles.keys())}"
                )
            profile = self._profiles[profile_name]
            merged_defaults = {**profile.defaults, **overrides}
            interfaces = self._resolve_interfaces(node, graph, profile, node_profiles, match)
            global_config, interface_config = self._resolve_configs(
                node, profile, interfaces, merged_defaults, graph_node_map
            )
            startup = None
            if profile.startup_config:
                build_vars_sc: dict[str, str | int] = {
                    "node_name": node.name,
                    **{k: str(v) for k, v in merged_defaults.items()},
                }
                startup = self._resolver.resolve_build_time(profile.startup_config, build_vars_sc)
            host = None
            control_address = None
            credential_ref = None
            kind = profile.kind
            vrf: str | None = None
            gnmi = None
            if match is not None and node.name in match.node_assignments:
                assigned = match.node_assignments[node.name]
                host = assigned.host
                control_address = assigned.control_address
                credential_ref = assigned.credentials
                kind = assigned.kind
                vrf = assigned.vrf
                gnmi = assigned.gnmi
            bound_nodes.append(
                BoundNode(
                    name=node.name,
                    role=node.role,
                    tier=node.tier,
                    group=node.group,
                    profile=profile_name,
                    kind=kind,
                    nos_version=profile.nos_version,
                    interfaces=interfaces,
                    global_config=global_config,
                    interface_config=interface_config,
                    routing=profile.routing,
                    startup_config_template=startup,
                    defaults=merged_defaults,
                    credential_ref=credential_ref,
                    host=host,
                    lldp_advisory=profile.lldp_advisory,
                    control_address=control_address,
                    vrf=vrf,
                    gnmi=gnmi,
                    config_mode=config_mode,
                    config_source=config_source,
                    qos=qos,
                    l2=l2,
                    counter_poll=counter_poll,
                )
            )
        return bound_nodes

    def _resolve_interfaces(
        self,
        node: GraphNode,
        graph: ExpandedGraph,
        profile: DeviceProfile,
        node_profiles: dict[str, DeviceProfile],
        match: MatchResult | None,
    ) -> list[BoundInterface]:
        l1_speed_mode = self._resolve_l1_speed_mode(node.name, profile, match)
        interfaces: list[BoundInterface] = []
        for link in graph.links:
            if link.src_node == node.name:
                peer_profile = node_profiles.get(link.dst_node, profile)
                interfaces.append(
                    BoundInterface(
                        name=self._resolve_name(node.name, link.src_port, profile, match),
                        port_index=link.src_port,
                        peer=link.dst_node,
                        peer_port=self._resolve_name(
                            link.dst_node, link.dst_port, peer_profile, match
                        ),
                        l1_speed_mode=l1_speed_mode,
                    )
                )
            elif link.dst_node == node.name:
                peer_profile = node_profiles.get(link.src_node, profile)
                interfaces.append(
                    BoundInterface(
                        name=self._resolve_name(node.name, link.dst_port, profile, match),
                        port_index=link.dst_port,
                        peer=link.src_node,
                        peer_port=self._resolve_name(
                            link.src_node, link.src_port, peer_profile, match
                        ),
                        l1_speed_mode=l1_speed_mode,
                    )
                )
        return interfaces

    def _resolve_l1_speed_mode(
        self,
        template_name: str,
        profile: DeviceProfile,
        match: MatchResult | None,
    ) -> str | None:
        """Resolve l1_speed_mode for a template node.

        Cascade: inventory-node override (when matched) beats profile default.
        Either layer leaving it None means "let the next layer decide".
        """
        if self._inventory is not None and match is not None:
            inv_key = match.physical_to_inv_key.get(template_name)
            if inv_key is not None:
                inv_node = self._inventory.nodes.get(inv_key)
                if inv_node is not None and inv_node.l1_speed_mode is not None:
                    return inv_node.l1_speed_mode
        return profile.l1_speed_mode

    @staticmethod
    def _resolve_name(
        node_name: str, port_index: int, profile: DeviceProfile, match: MatchResult | None
    ) -> str:
        if match is not None and (node_name, port_index) in match.interface_names:
            return str(match.interface_names[(node_name, port_index)])
        return profile.nos_interface_naming.resolve(port_index)

    def _resolve_configs(
        self,
        node: GraphNode,
        profile: DeviceProfile,
        interfaces: list[BoundInterface],
        defaults: dict[str, int | str],
        graph_node_map: dict[str, GraphNode],
    ) -> tuple[list[str], dict[str, list[str]]]:
        global_config: list[str] = []
        for tmpl in profile.global_config:
            build_vars: dict[str, str | int] = {
                "node_name": node.name,
                **{k: str(v) for k, v in defaults.items()},
            }
            global_config.append(self._resolver.resolve_build_time(tmpl, build_vars))
        interface_config: dict[str, list[str]] = {}
        for iface in interfaces:
            config_list = (
                profile.host_link_config
                if self._is_host_peer(node, iface, graph_node_map)
                else profile.fabric_link_config
            )
            resolved_cmds: list[str] = []
            for tmpl in config_list:
                build_vars = {
                    "interface": iface.name,
                    "node_name": node.name,
                    "peer_name": iface.peer,
                    **{k: str(v) for k, v in defaults.items()},
                }
                resolved_cmds.append(self._resolver.resolve_build_time(tmpl, build_vars))
            if resolved_cmds:
                interface_config[iface.name] = resolved_cmds
        return global_config, interface_config

    @staticmethod
    def _is_host_peer(
        node: GraphNode, iface: BoundInterface, graph_node_map: dict[str, GraphNode]
    ) -> bool:
        peer_node = graph_node_map.get(iface.peer)
        if peer_node is None:
            return False
        return node.role == NodeRole.HOST or peer_node.role == NodeRole.HOST

    def _bind_links(self, graph: ExpandedGraph, bound_nodes: list[BoundNode]) -> list[BoundLink]:
        node_map = {n.name: n for n in bound_nodes}
        links: list[BoundLink] = []
        for link in graph.links:
            src = node_map[link.src_node]
            dst = node_map[link.dst_node]
            src_iface = next(
                i
                for i in src.interfaces
                if i.peer == link.dst_node and i.port_index == link.src_port
            )
            dst_iface = next(
                i
                for i in dst.interfaces
                if i.peer == link.src_node and i.port_index == link.dst_port
            )
            links.append(
                BoundLink(
                    src_node=link.src_node,
                    src_port=src_iface.name,
                    dst_node=link.dst_node,
                    dst_port=dst_iface.name,
                )
            )
        return links
