"""Typer-free build core shared by the multi-file CLI path and the
single-file resolver path. Lifts the deterministic expand+build+allocate
logic out of fabricgym/_cli/fabric.py so both authoring surfaces produce a
byte-identical BoundTopology.

Live-adopt (source: adopt against real devices) and all file I/O stay in the
CLI. For source: adopt this core leaves L3 null; `fabricgym fabric adopt
--apply` populates it from live devices afterward.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Any

from fabricgym._application.topology_builder import TopologyBuilder
from fabricgym._domain.fabric.binding import RoleBinding
from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.inventory import PhysicalInventory
from fabricgym._domain.fabric.platform import PlatformMapping
from fabricgym._domain.fabric.profile import DeviceProfile
from fabricgym._domain.fabric.spec import LinkAddressSpec
from fabricgym._domain.fabric.templates.registry import TemplateDefinition


def build_topology(
    *,
    name: str,
    template_defn: TemplateDefinition,
    params: dict[str, int | str],
    role_binding: RoleBinding,
    profiles: dict[str, DeviceProfile],
    platform_name: str,
    platform_mapping: PlatformMapping,
    inventory: PhysicalInventory | None,
    binding_label: str | None,
    config_read_dirs: list[Path] | None = None,
    link_addresses: list[LinkAddressSpec] | None = None,
) -> BoundTopology:
    from fabricgym._domain.fabric.builtin import ReservedNameError, is_reserved

    if is_reserved(name):
        raise ReservedNameError(
            f"'{name}' is reserved for the built-in localhost topology; choose another name"
        )
    from fabricgym._infrastructure.fabric.deployers import get_deployer

    deployer = get_deployer(platform_mapping.deployer_name, platform_name=platform_name)
    builder = TopologyBuilder(
        profiles=profiles,
        binding=role_binding,
        platform=platform_name,
        inventory=inventory,
        binding_label=binding_label,
        inventory_required="inventory" in deployer.needs,
    )
    template_obj = template_defn.template_factory()
    bound = builder.build(
        name=name, template=template_obj, params=dict(params), template_name=template_defn.name
    )

    if platform_mapping.addressing.source == "allocate":
        from fabricgym._domain.fabric.config_template import ConfigTemplate
        from fabricgym._infrastructure.fabric.addressing import AddressAllocator

        plan = AddressAllocator(platform_mapping.addressing).allocate(bound, overrides={})
        new_nodes = []
        sorted_node_names = sorted(n.name for n in bound.nodes)
        for node in bound.nodes:
            new_ifaces = [
                iface.model_copy(
                    update={
                        "ip": plan.get_ip(node.name, iface.name),
                        "prefix_len": plan.get_prefix_len(node.name, iface.name),
                    }
                )
                for iface in node.interfaces
            ]
            updates: dict[str, Any] = {"interfaces": new_ifaces}
            if node.routing and any("bgp" in r for r in node.routing):
                node_idx = sorted_node_names.index(node.name)
                asn_base = 65001
                for routing_name in node.routing:
                    if "bgp" in routing_name:
                        try:
                            tmpl = ConfigTemplate.load_by_name(
                                routing_name, read_dirs=config_read_dirs
                            )
                            asn_base = int(tmpl.constants.get("asn_base", asn_base))  # type: ignore[arg-type]
                        except FileNotFoundError:
                            pass
                        break
                updates["bgp_asn"] = asn_base + node_idx
            new_nodes.append(node.model_copy(update=updates))
        bound = bound.model_copy(update={"nodes": new_nodes})

    # source in ("none", "adopt"): leave L3 null. Live-adopt is a CLI post-step.

    if link_addresses:
        by_end: dict[tuple[str, int], str] = {}
        for la in link_addresses:
            for node_name, port, ip in (
                (la.a[0], la.a[1], la.a_ip),
                (la.b[0], la.b[1], la.b_ip),
            ):
                if not ip:
                    continue
                if "/" not in ip:
                    raise ValueError(
                        f"addressing.links IP '{ip}' must be CIDR notation (e.g. 192.168.0.0/31)"
                    )
                try:
                    ipaddress.ip_interface(ip)
                except ValueError as exc:
                    raise ValueError(
                        f"addressing.links IP '{ip}' must be CIDR notation (e.g. 192.168.0.0/31)"
                    ) from exc
                key = (node_name, port)
                if key in by_end:
                    raise ValueError(
                        f"addressing.links lists endpoint {key} more than once "
                        f"({by_end[key]} vs {ip})"
                    )
                by_end[key] = ip
        new_nodes = []
        for node in bound.nodes:
            ifaces = []
            for iface in node.interfaces:
                planned = by_end.pop((node.name, iface.port_index), None)
                if planned:
                    ip, prefix = planned.split("/")
                    iface = iface.model_copy(update={"ip": ip, "prefix_len": int(prefix)})
                ifaces.append(iface)
            new_nodes.append(node.model_copy(update={"interfaces": ifaces}))
        if by_end:
            raise ValueError(
                f"addressing.links references endpoints not in the fabric: {sorted(by_end)}"
            )
        bound = bound.model_copy(update={"nodes": new_nodes})

    if platform_mapping.addressing.source == "allocate":
        # Stamped last, from the final interface addresses: addressing.links
        # overrides can move a node's first interface, and deploy renders
        # `bgp router-id` from there (address_plan_from_bound).
        from fabricgym._infrastructure.fabric.addressing import address_plan_from_bound

        final_plan = address_plan_from_bound(bound)
        bound = bound.model_copy(
            update={
                "nodes": [
                    n.model_copy(update={"router_id": final_plan.fabric_ip(n.name)})
                    if n.bgp_asn is not None
                    else n
                    for n in bound.nodes
                ]
            }
        )

    from fabricgym._domain.telemetry_sources import resolve_node_telemetry
    from fabricgym._infrastructure.fabric.bound_validation import check_kinds_mapped
    from fabricgym._infrastructure.telemetry.gnmic import _profile

    # Its message (how plugins contribute mappings) is the better one for an unmapped kind.
    check_kinds_mapped(bound.nodes, platform_mapping)
    telemetry = resolve_node_telemetry(
        bound.nodes, platform_mapping, lambda kind: _profile(kind) is not None
    )
    return bound.model_copy(
        update={
            "nodes": [n.model_copy(update={"telemetry": telemetry[n.name]}) for n in bound.nodes]
        }
    )
