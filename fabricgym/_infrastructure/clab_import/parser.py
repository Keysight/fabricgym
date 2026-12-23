"""Parse containerlab topology files / topology-data.json into a normalized
ClabLab. Pure: no fabricgym domain imports, no I/O beyond the passed text."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

import yaml


class ClabImportError(ValueError):
    pass


# Legacy kind names still seen in the wild (deprecated ~clab 0.48-0.51).
KIND_ALIASES: dict[str, str] = {
    "srl": "nokia_srlinux",
    "ceos": "arista_ceos",
    "vr-nokia_sros": "nokia_sros",
    "vr-juniper_vqfx": "juniper_vqfx",
    "vr-cisco_n9kv": "cisco_n9kv",
}

# Reserved non-node endpoint names in brief link form.
SPECIAL_ENDPOINTS = frozenset({"mgmt-net", "host", "macvlan"})

_ENV_RE = re.compile(r"\$\{(\w+)(?::[-=]([^}]*))?\}")
_GO_TMPL_RE = re.compile(r"\{\{.*?\}\}", re.DOTALL)


@dataclass
class ClabNode:
    name: str
    kind: str
    image: str | None = None
    group: str | None = None
    mgmt_ipv4: str | None = None
    startup_config: str | None = None
    labels: dict = field(default_factory=dict)


@dataclass
class ClabLink:
    a_node: str
    a_iface: str
    b_node: str
    b_iface: str
    a_ip: str | None = None
    b_ip: str | None = None
    mtu: int | None = None


@dataclass
class ClabLab:
    name: str
    nodes: dict[str, ClabNode]
    links: list[ClabLink]
    mgmt_ipv4_subnet: str | None = None


def _expand_env(text: str) -> str:
    def sub(m: re.Match) -> str:
        return os.environ.get(m.group(1), m.group(2) if m.group(2) is not None else "")

    return _ENV_RE.sub(sub, text)


def _cascade(node: dict, group_cfg: dict, kind_cfg: dict, defaults: dict, key: str):
    for tier in (node, group_cfg, kind_cfg, defaults):
        if key in tier:
            return tier[key]
    return None


def _norm_kind(kind: str | None) -> str:
    if kind is None:
        raise ClabImportError("node has no kind anywhere in the node/group/kind/defaults cascade")
    return KIND_ALIASES.get(kind, kind)


def _parse_link(raw: dict) -> ClabLink:
    eps = raw.get("endpoints")
    if eps and isinstance(eps[0], str):  # brief form "node:iface"
        (a_node, a_iface), (b_node, b_iface) = (e.split(":", 1) for e in eps)
        ips = raw.get("ipv4") or [None, None]
        return ClabLink(
            a_node,
            a_iface,
            b_node,
            b_iface,
            a_ip=ips[0],
            b_ip=ips[1] if len(ips) > 1 else None,
            mtu=raw.get("mtu"),
        )
    if eps:  # extended form
        if len(eps) != 2:
            raise ClabImportError(f"link has {len(eps)} endpoint(s); expected 2: {raw!r}")
        a, b = eps[0], eps[1]
        return ClabLink(
            a["node"],
            a["interface"],
            b["node"],
            b["interface"],
            a_ip=a.get("ipv4"),
            b_ip=b.get("ipv4"),
            mtu=raw.get("mtu"),
        )
    raise ClabImportError(f"link entry has no endpoints: {raw!r}")


def parse_clab_yaml(text: str) -> ClabLab:
    if _GO_TMPL_RE.search(text):
        raise ClabImportError(
            "topology uses Go template syntax; render it with containerlab first, "
            "or import the deployed lab's topology-data.json instead"
        )
    data = yaml.safe_load(_expand_env(text))
    if not isinstance(data, dict) or "topology" not in data:
        raise ClabImportError("not a containerlab topology: missing top-level 'topology'")
    topo = data["topology"]
    defaults = topo.get("defaults", {}) or {}
    kinds = topo.get("kinds", {}) or {}
    groups = topo.get("groups", {}) or {}
    nodes: dict[str, ClabNode] = {}
    for name, raw in (topo.get("nodes") or {}).items():
        raw = raw or {}
        group = raw.get("group")
        group_cfg = groups.get(group, {}) if group else {}
        kind_raw = _cascade(raw, group_cfg, {}, defaults, "kind")
        kind = _norm_kind(kind_raw)
        kind_cfg = kinds.get(kind, {}) if kind else {}
        nodes[name] = ClabNode(
            name=name,
            kind=kind,
            image=_cascade(raw, group_cfg, kind_cfg, defaults, "image"),
            group=group,
            mgmt_ipv4=raw.get("mgmt-ipv4"),
            startup_config=_cascade(raw, group_cfg, kind_cfg, defaults, "startup-config"),
            labels=raw.get("labels", {}) or {},
        )
    links = [_parse_link(raw) for raw in (topo.get("links") or [])]
    mgmt = (data.get("mgmt") or {}).get("ipv4-subnet")
    return ClabLab(
        name=data.get("name", "imported"), nodes=nodes, links=links, mgmt_ipv4_subnet=mgmt
    )


def _parse_topology_data_link(raw: dict) -> ClabLink:
    if not isinstance(raw, dict):
        raise ClabImportError(
            f"topology-data link entry must be a dict, got {type(raw).__name__}: {raw!r}"
        )
    eps = raw.get("endpoints")
    if not isinstance(eps, dict) or "a" not in eps or "z" not in eps:
        raise ClabImportError(f"topology-data link entry missing endpoints.a/endpoints.z: {raw!r}")
    a, z = eps["a"], eps["z"]
    for side, ep in (("a", a), ("z", z)):
        if not isinstance(ep, dict) or "node" not in ep or "interface" not in ep:
            raise ClabImportError(
                f"topology-data link endpoint '{side}' missing node/interface: {ep!r}"
            )
    return ClabLink(
        a_node=a["node"],
        a_iface=a["interface"],
        b_node=z["node"],
        b_iface=z["interface"],
        a_ip=a.get("ipv4") or None,
        b_ip=z.get("ipv4") or None,
    )


def parse_topology_data(text: str) -> ClabLab:
    data = json.loads(text)
    nodes = {}
    for name, raw in (data.get("nodes") or {}).items():
        if not isinstance(raw, dict):
            raise ClabImportError(
                f"node '{name}' must be a dict, got {type(raw).__name__}: {raw!r}"
            )
        nodes[name] = ClabNode(
            name=name,
            kind=_norm_kind(raw.get("kind")),
            image=raw.get("image"),
            group=raw.get("group") or None,
            mgmt_ipv4=raw.get("mgmt-ipv4-address"),
            labels=raw.get("labels") or {},
        )
    links = [_parse_topology_data_link(lk) for lk in (data.get("links") or [])]
    mgmt = (((data.get("clab") or {}).get("config") or {}).get("mgmt") or {}).get("ipv4-subnet")
    return ClabLab(
        name=data.get("name", "imported"), nodes=nodes, links=links, mgmt_ipv4_subnet=mgmt
    )
