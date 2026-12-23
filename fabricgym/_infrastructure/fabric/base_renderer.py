"""Shared deploy-time variable resolution for renderers."""

from __future__ import annotations

import ipaddress
from pathlib import Path

from fabricgym._application.template_resolver import TemplateResolver
from fabricgym._domain.fabric.bound import BoundNode, BoundTopology
from fabricgym._domain.fabric.config_template import ConfigTemplate, ExpansionBlock
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.platform import PlatformMapping
from fabricgym._infrastructure.fabric.addressing import AddressPlan

_BUILTIN_SOURCES = frozenset({"fabric_peers", "interfaces"})


class BaseRenderer:
    """Base class for renderers that resolve deploy-time template variables."""

    def __init__(self, platform: PlatformMapping, config_dirs: list[Path] | None = None) -> None:
        self._platform = platform
        self._resolver = TemplateResolver()
        self._config_cache: dict[str, ConfigTemplate] = {}
        self._config_dirs = config_dirs

    def _load_config_template(self, name: str) -> ConfigTemplate:
        if name not in self._config_cache:
            self._config_cache[name] = ConfigTemplate.load_by_name(name, self._config_dirs)
        return self._config_cache[name]

    def resolve_node_commands(
        self, node: BoundNode, plan: AddressPlan, bound: BoundTopology | None = None
    ) -> list[str]:
        """Resolve deploy-time variables in a node's config templates.

        When the node has a ``routing`` reference and *bound* is provided,
        each config template is loaded, its expansion blocks are evaluated,
        the body is resolved, and commands to write the config file and start
        the daemon are appended.
        """
        node_map: dict[str, BoundNode] = {}
        if bound is not None:
            node_map = {n.name: n for n in bound.nodes}

        # Global config
        commands: list[str] = []
        for tmpl in node.global_config:
            commands.append(self._resolver.resolve_deploy_time(tmpl, {}))

        # Interface config
        commands.extend(self.resolve_interface_config(node, plan))

        # Routing config templates
        if node.routing and bound is not None:
            for routing_name in node.routing:
                commands.extend(self._resolve_routing(node, plan, node_map, routing_name))

        return commands

    def resolve_interface_config(self, node: BoundNode, plan: AddressPlan) -> list[str]:
        """Resolve deploy-time variables in a node's ``interface_config`` templates only.

        Factored out of :meth:`resolve_node_commands` so callers that need
        just the interface-level commands (e.g. filtering for the route
        lines within a linux host's ``host_link_config``) can resolve them
        without also pulling in global/routing config.
        """
        commands: list[str] = []
        for iface in node.interfaces:
            ip = plan.get_ip(node.name, iface.name)
            prefix_len = plan.get_prefix_len(node.name, iface.name)
            peer_ip = plan.get_ip(iface.peer, iface.peer_port)
            for tmpl in node.interface_config.get(iface.name, []):
                commands.append(
                    self._resolver.resolve_deploy_time(
                        tmpl,
                        {
                            "ip": ip or "",
                            "prefix_len": str(prefix_len) if prefix_len else "",
                            "peer_ip": str(peer_ip) if peer_ip else "",
                        },
                    )
                )
        return commands

    @staticmethod
    def _node_index(node_name: str, node_map: dict[str, BoundNode]) -> int:
        """Stable index for a node (alphabetical order)."""
        return sorted(node_map.keys()).index(node_name)

    @classmethod
    def _asn(cls, node: BoundNode, node_map: dict[str, BoundNode], asn_base: int) -> int:
        """The node's BGP ASN: the one the bound carries (stamped at build or
        adopted from the switch), else ``asn_base`` + its alphabetical index."""
        if node.bgp_asn is not None:
            return node.bgp_asn
        return asn_base + cls._node_index(node.name, node_map)

    def _expand_fabric_peers(
        self,
        block: ExpansionBlock,
        node: BoundNode,
        plan: AddressPlan,
        node_map: dict[str, BoundNode],
        asn_base: int,
        node_idx: int,
    ) -> list[str]:
        """Expand a block once per fabric-facing neighbor."""
        lines: list[str] = []
        for iface in node.interfaces:
            peer_node = node_map.get(iface.peer)
            if not peer_node:
                continue
            is_host_peer = node.role == NodeRole.HOST or peer_node.role == NodeRole.HOST
            if is_host_peer:
                continue
            peer_ip = plan.get_ip(iface.peer, iface.peer_port)
            peer_idx = self._node_index(iface.peer, node_map)
            peer_vars: dict[str, str | int] = {
                "peer_ip": str(peer_ip) if peer_ip else "",
                "peer_name": iface.peer,
                "peer_index": peer_idx,
                "peer_tier": peer_node.tier,
                "local_asn": self._asn(node, node_map, asn_base),
                "peer_asn": self._asn(peer_node, node_map, asn_base),
                "asn_base": asn_base,
                "node_index": node_idx,
            }
            for line_tmpl in block.template:
                lines.append(self._resolver.resolve_deploy_time(line_tmpl, peer_vars))
        return lines

    def _expand_interfaces(
        self,
        block: ExpansionBlock,
        node: BoundNode,
        plan: AddressPlan,
        node_map: dict[str, BoundNode],
    ) -> list[str]:
        """Expand a block once per interface of *node* that has an address,
        fabric and host links alike, in interface order."""
        lines: list[str] = []
        for iface in node.interfaces:
            ip = plan.get_ip(node.name, iface.name)
            prefix_len = plan.get_prefix_len(node.name, iface.name)
            if not ip or not prefix_len:
                continue
            peer_node = node_map.get(iface.peer)
            is_host_link = node.role == NodeRole.HOST or (
                peer_node is not None and peer_node.role == NodeRole.HOST
            )
            network = ipaddress.ip_interface(f"{ip}/{prefix_len}").network.network_address
            iface_vars: dict[str, str | int] = {
                "interface": iface.name,
                "ip": str(ip),
                "prefix_len": prefix_len,
                "network": str(network),
                "peer_name": iface.peer,
                "is_host_link": "true" if is_host_link else "false",
            }
            for line_tmpl in block.template:
                lines.append(self._resolver.resolve_deploy_time(line_tmpl, iface_vars))
        return lines

    def _expand_constants_list(
        self,
        block: ExpansionBlock,
        constants: dict[str, int | str | list[dict[str, int | str]]],
    ) -> list[str]:
        """Expand a block once per item in a constants list."""
        items = constants.get(block.over)
        if items is None:
            available = sorted(k for k, v in constants.items() if isinstance(v, list))
            raise ValueError(
                f"Expansion 'over: {block.over}' not found. "
                f"Must be a constants key (available lists: {available}) "
                f"or a built-in source ({sorted(_BUILTIN_SOURCES)})"
            )
        if not isinstance(items, list):
            raise ValueError(
                f"Expansion 'over: {block.over}' references constants.{block.over} "
                f"which must be a list of dicts, got {type(items).__name__}"
            )
        lines: list[str] = []
        for item in items:
            item_vars: dict[str, str | int] = dict(item)
            for line_tmpl in block.template:
                lines.append(self._resolver.resolve_deploy_time(line_tmpl, item_vars))
        return lines

    def _resolve_routing_body(
        self,
        node: BoundNode,
        plan: AddressPlan,
        node_map: dict[str, BoundNode],
        routing_name: str,
    ) -> tuple[str, ConfigTemplate]:
        """Resolve a routing template body and return (resolved_body, template)."""
        tmpl = self._load_config_template(routing_name)
        asn_base = int(tmpl.constants.get("asn_base", 65001))  # type: ignore[arg-type]
        node_idx = self._node_index(node.name, node_map)

        # Evaluate all expansion blocks
        expansion_results: dict[str, str] = {}
        for block_name, block in tmpl.expand.items():
            if block.over == "fabric_peers":
                lines = self._expand_fabric_peers(block, node, plan, node_map, asn_base, node_idx)
            elif block.over == "interfaces":
                lines = self._expand_interfaces(block, node, plan, node_map)
            else:
                lines = self._expand_constants_list(block, tmpl.constants)
            expansion_results[block_name] = "\n".join(lines)

        # Body variables — raw topology primitives + template constants + expansions
        fabric_ip = plan.fabric_ip(node.name) or ""
        # The bound's router id (stamped at build or adopted), else the fabric IP.
        router_id = node.router_id or fabric_ip
        for var, value in (("fabric_ip", fabric_ip), ("router_id", router_id)):
            if not value and f"{{{var}}}" in tmpl.body:
                # Rendering a blank here would produce syntactically invalid
                # daemon config (e.g. `bgp router-id ` with no value) that only
                # fails after the file has been pushed to the device.
                raise ValueError(
                    f"routing template '{routing_name}' for node '{node.name}' "
                    f"references {{{var}}}, but the node has no router id and the "
                    f"address plan has no fabric_ip for it; refusing to render a "
                    f"blank value"
                )
        # Scalar constants only (skip list-valued constants used by expansions)
        scalar_constants = {k: v for k, v in tmpl.constants.items() if not isinstance(v, list)}
        body_vars: dict[str, str | int] = {
            **scalar_constants,
            "fabric_ip": fabric_ip,
            "router_id": router_id,
            "node_name": node.name,
            "node_index": node_idx,
            "node_tier": node.tier,
            "node_role": node.role.value,
            "asn_base": asn_base,
            "local_asn": self._asn(node, node_map, asn_base),
            **expansion_results,
        }
        resolved_body = self._resolver.resolve_deploy_time(tmpl.body, body_vars)

        # Strip blank lines from resolved body
        resolved_body = "\n".join(line for line in resolved_body.split("\n") if line.strip())
        return resolved_body, tmpl

    def _resolve_routing(
        self,
        node: BoundNode,
        plan: AddressPlan,
        node_map: dict[str, BoundNode],
        routing_name: str,
    ) -> list[str]:
        """Load config template, evaluate expansions, resolve body, return exec commands.

        Used for exec-based config delivery (Linux containers, SONiC, etc.).
        """
        resolved_body, tmpl = self._resolve_routing_body(node, plan, node_map, routing_name)

        # Write config file via base64 + decode to avoid heredoc quoting
        # hazards: the prior `sh -c 'cat > ... << "EOF"'` form broke if
        # the body contained a single quote (closed the outer quoting) or
        # the literal string EOF (terminated the heredoc early). Base64
        # contains only safe characters, so the outer single-quoted shell
        # argument is always intact regardless of body content.
        import base64 as _b64

        encoded = _b64.b64encode(resolved_body.encode("utf-8")).decode("ascii")
        commands = [f"sh -c 'echo {encoded} | base64 -d > {tmpl.config_path}'"]
        if tmpl.start_command:
            commands.append(tmpl.start_command)
        return commands

    def resolve_startup_config(
        self,
        node: BoundNode,
        plan: AddressPlan,
        bound: BoundTopology,
    ) -> str:
        """Generate a startup-config for vrnetlab nodes (NX-OS, IOS-XR, etc.).

        Assembles global config, interface config, and routing templates into
        a single CLI config block suitable for the ``startup-config`` field.
        """
        node_map = {n.name: n for n in bound.nodes}
        sections: list[str] = []

        # Global config
        for tmpl in node.global_config:
            sections.append(self._resolver.resolve_deploy_time(tmpl, {}))

        # Interface config — each interface's commands are already NX-OS CLI lines
        for iface in node.interfaces:
            ip = plan.get_ip(node.name, iface.name)
            prefix_len = plan.get_prefix_len(node.name, iface.name)
            peer_ip = plan.get_ip(iface.peer, iface.peer_port)
            iface_lines: list[str] = []
            for tmpl in node.interface_config.get(iface.name, []):
                iface_lines.append(
                    self._resolver.resolve_deploy_time(
                        tmpl,
                        {
                            "ip": ip or "",
                            "prefix_len": str(prefix_len) if prefix_len else "",
                            "peer_ip": str(peer_ip) if peer_ip else "",
                        },
                    )
                )
            if iface_lines:
                sections.append("\n".join(iface_lines))

        # Routing config templates — inline the resolved body directly
        if node.routing:
            for routing_name in node.routing:
                resolved_body, _tmpl = self._resolve_routing_body(
                    node, plan, node_map, routing_name
                )
                sections.append(resolved_body)

        # Strip all `!` lines (comments and separators) — containerlab
        # truncates startup-config files at bare `!` lines when copying
        # them into the vrnetlab container's /config/ directory.
        joined = "\n".join(sections)
        lines = []
        for line in joined.split("\n"):
            if line.strip().startswith("!"):
                continue
            lines.append(line)
        return "\n".join(lines)
