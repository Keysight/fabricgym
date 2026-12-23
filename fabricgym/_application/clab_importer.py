"""One-shot containerlab -> FabricSpec conversion (docs/site/contributing/design/fabric-model.md#d-import, #d-explicit, #d-verbatim).

Pure: file I/O is injected (read_startup_config); the CLI wraps it."""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from typing import Callable

from fabricgym._infrastructure.clab_import.parser import (
    SPECIAL_ENDPOINTS,
    ClabLab,
    ClabLink,
)
from fabricgym._infrastructure.fabric import nos_registry
from fabricgym._infrastructure.fabric.nos_registry import ClabImportRule

_GROUP_ROLES = {
    "spine": "spine",
    "superspine": "super_spine",
    "super_spine": "super_spine",
    "leaf": "leaf",
    "rail": "rail",
    "host": "host",
}
_NAME_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"^super[_-]?spine", re.I), "super_spine"),
    (re.compile(r"^spine", re.I), "spine"),
    (re.compile(r"^rail", re.I), "rail"),
    (re.compile(r"^(leaf|tor|switch)", re.I), "leaf"),
    (re.compile(r"^(h|host|srv|server)\d*", re.I), "host"),
]


def _import_rules() -> list[ClabImportRule]:
    """Every definition's containerlab import rules, image-naming rules first,
    and within each group core's own before an outside plugin's, so a plugin's
    overlapping rule cannot take a node core's rules already import."""
    registry = nos_registry.default_nos_registry()
    rules = [
        (not registry.is_core(defn), rule)
        for defn in registry.definitions()
        for rule in defn.clab_import
    ]
    return [
        rule
        for _, rule in sorted(rules, key=lambda item: (item[1].image_contains is None, item[0]))
    ]


def _nos_for(node_name: str, kind: str, image: str | None) -> str:
    """The FabricGym NOS for a clab node, from its kind and, where one kind
    covers two NOSes, its image. A kind no rule names stops the import: a
    silent default would build, say, an SR Linux switch as SONiC."""
    image = image or ""
    rules = _import_rules()
    for rule in rules:
        if rule.clab_kind == kind and (rule.image_contains is None or rule.image_contains in image):
            return rule.nos
    raise ValueError(
        f"node {node_name!r} has clab kind {kind!r}, which FabricGym has no NOS for; "
        f"supported kinds: {', '.join(sorted({rule.clab_kind for rule in rules}))}"
    )


@dataclass
class ImportResult:
    fabric: dict
    site: dict | None
    configs: dict[str, str]
    losses: list[str]
    hints: dict[str, str] = field(default_factory=dict)


def _infer_role(name: str, group: str | None, overrides: dict[str, str]) -> str | None:
    for glob, role in overrides.items():
        if fnmatch.fnmatch(name, glob):
            return role
    if group and group.lower() in _GROUP_ROLES:
        return _GROUP_ROLES[group.lower()]
    for pattern, role in _NAME_PATTERNS:
        if pattern.match(name):
            return role
    return None


def _is_fabric_link(link: ClabLink) -> bool:
    return link.a_node not in SPECIAL_ENDPOINTS and link.b_node not in SPECIAL_ENDPOINTS


def import_lab(
    lab: ClabLab,
    *,
    name: str | None,
    role_overrides: dict[str, str],
    includes: dict[str, str],
    keep_configs: bool,
    read_startup_config: Callable[[str], str] | None,
    emit_site: bool,
) -> ImportResult:
    losses: list[str] = []
    hints: dict[str, str] = {}
    fabric_name = name or lab.name

    linked = {n for lk in lab.links if _is_fabric_link(lk) for n in (lk.a_node, lk.b_node)}
    roles: dict[str, str] = {}
    nos: dict[str, str] = {}
    for node_name, node in lab.nodes.items():
        role = includes.get(node_name) or _infer_role(node_name, node.group, role_overrides)
        if node_name not in linked and node_name not in includes:
            losses.append(
                f"node {node_name!r} has no fabric links (sidecar?) — skipped; "
                f"re-run with --include {node_name}=<role> to keep it"
            )
            continue
        if role is None:
            raise ValueError(
                f"cannot classify node {node_name!r} (no group, no name pattern); "
                f"re-run with --role '{node_name}=<spine|leaf|host>'"
            )
        roles[node_name] = role
        nos[node_name] = _nos_for(node_name, node.kind, node.image)
        if node.kind != "linux":
            hints[node_name] = f"source kind: {node.kind} (image {node.image})"

    # Deterministic port indexes per node, in link order.
    next_port: dict[str, int] = {}

    def port_of(node: str) -> int:
        next_port[node] = next_port.get(node, 0) + 1
        return next_port[node]

    graph_links, addr_links = [], []
    for lk in lab.links:
        if not _is_fabric_link(lk):
            losses.append(
                f"link {lk.a_node}:{lk.a_iface} <-> {lk.b_node}:{lk.b_iface} "
                f"is not a node-to-node fabric link — dropped"
            )
            continue
        ghost_nodes = [n for n in (lk.a_node, lk.b_node) if n not in lab.nodes]
        if ghost_nodes:
            for name in ghost_nodes:
                losses.append(
                    f"link {lk.a_node}:{lk.a_iface} <-> {lk.b_node}:{lk.b_iface} "
                    f"references undefined node {name!r} — dropped"
                )
            continue
        if lk.a_node not in roles or lk.b_node not in roles:
            # Endpoint names a node that exists in lab.nodes but was excluded
            # from `roles` (a skipped sidecar); its loss line was already
            # emitted above, in the node-classification loop.
            continue
        a, b = [lk.a_node, port_of(lk.a_node)], [lk.b_node, port_of(lk.b_node)]
        graph_links.append({"a": a, "b": b})
        if lk.a_ip or lk.b_ip:
            addr_links.append(
                {
                    "a": list(a),
                    "b": list(b),
                    **({"a_ip": lk.a_ip} if lk.a_ip else {}),
                    **({"b_ip": lk.b_ip} if lk.b_ip else {}),
                }
            )

    fabric: dict = {
        "fabric": fabric_name,
        "topology": "explicit",
        "graph": {
            "nodes": [{"name": n, "role": r} for n, r in sorted(roles.items())],
            "links": graph_links,
        },
    }
    if addr_links:
        fabric["addressing"] = {"links": addr_links}

    configs: dict[str, str] = {}
    node_overrides: dict[str, dict] = {n: {"nos": nos[n]} for n in sorted(roles)}
    for node_name in roles:
        node = lab.nodes[node_name]
        if node.startup_config and keep_configs and read_startup_config is not None:
            if "://" in node.startup_config:
                losses.append(f"startup-config URL for {node_name!r} not fetched; copy it locally")
                continue
            configs[node_name] = read_startup_config(node.startup_config)
            node_overrides[node_name]["config"] = {
                "mode": "verbatim",
                "source": f"{fabric_name}.configs/{node_name}.cfg",
                "nos": nos[node_name],
            }
        elif node.startup_config:
            losses.append(f"startup-config for {node_name!r} dropped (--no-verbatim-config)")
    if node_overrides:
        fabric["nodes"] = node_overrides

    site: dict | None = None
    if emit_site:
        site = {"site": f"{fabric_name}-clab", "where": "containerlab"}
    return ImportResult(fabric=fabric, site=site, configs=configs, losses=losses, hints=hints)
