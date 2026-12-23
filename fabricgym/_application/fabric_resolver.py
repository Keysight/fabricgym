"""Resolve a (FabricSpec, SiteSpec) pair into the multi-file inputs
build_topology consumes. See
docs/site/contributing/design/fabric-model.md#resolution."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from fabricgym._application.fabric_defaults import (
    EMULATOR_NOS,
    QOS_VOCABULARY,
    expand_role,
    merge_role,
    profile_for,
)
from fabricgym._config.fabric_paths import resolve_named
from fabricgym._domain.fabric.binding import NodeOverride, RoleBinding
from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.discovered import SiteDiscovered
from fabricgym._domain.fabric.graph import ExpandedGraph, NodeRole
from fabricgym._domain.fabric.inventory import (
    InventoryDefaults,
    InventoryLink,
    InventoryNode,
    PhysicalInventory,
    natural_sort_key,
)
from fabricgym._domain.fabric.platform import (
    PlatformMapping,
    PlatformRoleDefaults,
    default_deployer_for,
)
from fabricgym._domain.fabric.profile import DeviceProfile
from fabricgym._domain.fabric.site import HostBinding, RoleHosts, SiteSpec
from fabricgym._domain.fabric.spec import (
    ChassisSpec,
    CounterPollConfig,
    FabricSpec,
    GnmiSpec,
    L2Config,
    LinkAddressSpec,
    RoleConfig,
)
from fabricgym._domain.fabric.templates.registry import TemplateDefinition
from fabricgym._infrastructure.fabric import nos_registry

_LOGICAL_ROLES = ("spine", "leaf", "host")

# Inverse of fabric_defaults.expand_role: NodeRole -> logical role. Used to
# derive a spec.nodes override's cascade role from the node's ACTUAL graph
# role, not a name-prefix guess (see review finding C1 on commit d91e833 --
# explicit-graph node names like "sw1" don't start with spine/leaf/host and
# must not silently fall through to the host cascade).
_ROLE_TO_LOGICAL: dict[NodeRole, str] = {
    NodeRole.SPINE: "spine",
    NodeRole.SUPER_SPINE: "spine",
    NodeRole.LEAF: "leaf",
    NodeRole.RAIL: "leaf",
    NodeRole.HOST: "host",
}

# Site inventory role fields, in the order they're processed. Maps a
# SiteInventorySpec attribute name to (NodeRole, logical role).
_ROLE_FIELDS: tuple[tuple[str, NodeRole, str], ...] = (
    ("spines", NodeRole.SPINE, "spine"),
    ("leaves", NodeRole.LEAF, "leaf"),
    ("super_spines", NodeRole.SUPER_SPINE, "spine"),
    ("rails", NodeRole.RAIL, "leaf"),
    ("hosts", NodeRole.HOST, "host"),
)


def _check_profile_conflict(over: RoleConfig) -> None:
    """Raise if a single tier sets `profile` together with `nos`/`presets`/`routing`."""
    if over.profile is not None and (
        over.nos is not None or over.presets is not None or over.routing is not None
    ):
        raise ValueError(
            f"role/node config sets `profile: {over.profile}` together with "
            f"`nos`/`presets`/`routing`; these are mutually exclusive ways to "
            f"choose a device — set one or the other, not both."
        )


def _merge_tier(base: RoleConfig, over: RoleConfig) -> RoleConfig:
    """Merge `over` into `base`, checking profile mutual-exclusion per tier.

    When `over` sets `profile` (but not `nos`/`presets`/`routing`), inherited
    auto-pick fields from `base` are cleared so `_profile_name` sees a clean state.
    """
    _check_profile_conflict(over)
    rc = merge_role(base, over)
    if over.profile is not None:
        # `profile` from this tier replaces the auto-pick path; clear any
        # nos/presets/routing inherited from lower tiers.
        rc = rc.model_copy(update={"nos": None, "presets": None, "routing": None})
    return rc


def _reject_tier_config(tier: RoleConfig, tier_label: str) -> None:
    """`config:` (a verbatim device blob) is per-node only: a single blob can't
    be shared across every node of a role without templating (out of scope).
    `RoleConfig` is reused verbatim for the `defaults:` and `roles:` tiers, so
    nothing at the model level stops an author writing `config:` there — it
    would otherwise silently apply only to nodes also listed under `nodes:`
    and be dropped for the rest (see review finding on commit 1cc3048).
    Reject it loudly here, at resolve time, before it can merge into a cascade."""
    if tier.config is not None:
        raise ValueError(
            f"{tier_label}: config: is per-node only; move it under "
            f"nodes:<node_name> (verbatim configs are one blob per node)"
        )


def _validate_qos(value: str | None) -> None:
    if value is not None and value not in QOS_VOCABULARY:
        raise ValueError(
            f"qos {value!r} is not a known profile; expected one of: "
            f"{', '.join(sorted(QOS_VOCABULARY))}"
        )


def resolve_cascade(
    spec: FabricSpec,
    role_defaults: PlatformRoleDefaults,
    logical_role: str,
    node_key: str | None = None,
) -> RoleConfig:
    """One role's RoleConfig: the platform file's `role_defaults:` entry, then
    the fabric file's `defaults:`, `roles:` and `nodes:` tiers on top."""
    rc = role_defaults.for_role(logical_role)
    if spec.defaults is not None:
        _reject_tier_config(spec.defaults, "defaults")
        rc = _merge_tier(rc, spec.defaults)
    if logical_role in spec.roles:
        _reject_tier_config(spec.roles[logical_role], f"roles.{logical_role}")
        _reject_host_counter_poll(spec.roles[logical_role], f"roles.{logical_role}", logical_role)
        rc = _merge_tier(rc, spec.roles[logical_role])
    if node_key is not None and node_key in spec.nodes:
        _reject_host_counter_poll(spec.nodes[node_key], f"nodes.{node_key}", logical_role)
        rc = _merge_tier(rc, spec.nodes[node_key])
    if logical_role == "host" and rc.counter_poll is not None:
        # A `defaults:` block is written for the switches; it does not reach hosts.
        rc = rc.model_copy(update={"counter_poll": None})
    _validate_qos(rc.qos)
    return rc


def _reject_host_counter_poll(tier: RoleConfig, tier_label: str, logical_role: str) -> None:
    """`counter_poll:` sets a switch's hardware counter refresh; a host has none."""
    if logical_role == "host" and tier.counter_poll is not None:
        raise ValueError(f"{tier_label}: counter_poll applies to switch roles only")


def normalize_presets(rc: RoleConfig) -> list[str]:
    if rc.presets is not None:
        return [p for p in rc.presets if p != "none"]
    if rc.routing is not None and rc.routing != "none":
        return [rc.routing]
    return []


def _profile_name(rc: RoleConfig, logical: str) -> str:
    """The profile name for a resolved RoleConfig: the direct `profile:` if set
    (auto-pick inputs must then be absent), else the (nos, role, presets) pick."""
    if rc.profile is not None:
        if rc.nos is not None or rc.presets is not None or rc.routing is not None:
            raise ValueError(
                f"role/node config sets `profile: {rc.profile}` together with "
                f"`nos`/`presets`/`routing`; these are mutually exclusive ways to "
                f"choose a device — set one or the other, not both."
            )
        return rc.profile
    if rc.nos is None:
        raise ValueError(f"cascade for role {logical!r} produced no nos; check shipped defaults")
    return profile_for(rc.nos, logical, normalize_presets(rc))


def _inventory_key_from_host(host: str) -> str:
    """Return the DNS first-label of a hostname.

    Used only to derive the emulator chassis's cable-reference/tag name (the
    chassis is not a fabric graph node, so it has no fabric name of its own).
    """
    return host.split(".")[0]


def _chassis_ref_name(chassis: ChassisSpec) -> str:
    """The chassis's cable-reference name + tag: first DNS label of its host."""
    return _inventory_key_from_host(chassis.host)


def _assert_emulator_kind(kind: Any) -> None:
    """Validate a chassis `kind` is a known emulator NOS."""
    if kind not in EMULATOR_NOS:
        raise ValueError(
            f"inventory.chassis.kind {kind!r} is not an emulator NOS; "
            f"expected one of {sorted(EMULATOR_NOS)}"
        )


def _check_emulator_consistency(
    spec: FabricSpec, site: SiteSpec, role_defaults: PlatformRoleDefaults
) -> None:
    """Enforce the chassis <-> emulator-NOS gate (replaces the --workload gate)."""
    chassis = site.inventory.chassis if site.inventory is not None else None
    if chassis is not None:
        _assert_emulator_kind(chassis.kind)
        return
    # No chassis: a host role resolving to an emulator NOS is an authoring error.
    host_nos = resolve_cascade(spec, role_defaults, "host").nos
    if host_nos in EMULATOR_NOS:
        raise ValueError(
            f"host NOS {host_nos!r} is an emulator and requires an "
            f"`inventory.chassis` block naming the chassis kind + host."
        )


def bind_inventory_hosts(
    role_hosts: RoleHosts, fabric_nodes: list[str]
) -> dict[str, str | HostBinding]:
    """Map fabric node names -> site host entries (D7: fabric names are canonical).

    Positional list: binds the role's fabric nodes in natural-sort order of
    their names ('spine2' binds before 'spine10' at >=10 nodes/role). Explicit
    map: keys must be fabric node names.
    """
    if isinstance(role_hosts, dict):
        unknown = set(role_hosts) - set(fabric_nodes)
        if unknown:
            raise ValueError(
                f"unknown fabric node {sorted(unknown)[0]!r} in site inventory map; "
                f"fabric defines: {', '.join(sorted(fabric_nodes, key=natural_sort_key))}"
            )
        return dict(role_hosts)
    sorted_nodes = sorted(fabric_nodes, key=natural_sort_key)
    if len(role_hosts) != len(fabric_nodes):
        raise ValueError(
            f"{len(fabric_nodes)} fabric nodes ({', '.join(sorted_nodes)}) "
            f"but {len(role_hosts)} host(s) in the site inventory list; counts must "
            f"match, or use an explicit {{fabric_node: host}} map"
        )
    return dict(zip(sorted_nodes, role_hosts, strict=True))


def resolve_binding(
    spec: FabricSpec,
    site: SiteSpec,
    graph: ExpandedGraph,
    *,
    role_defaults: PlatformRoleDefaults,
    spec_dir: Path | None = None,
) -> RoleBinding:
    _check_emulator_consistency(spec, site, role_defaults)
    chassis = site.inventory.chassis if site.inventory is not None else None
    defaults: dict[NodeRole, str] = {}
    qos_defaults: dict[NodeRole, str] = {}
    l2_defaults: dict[NodeRole, L2Config] = {}
    counter_poll_defaults: dict[NodeRole, CounterPollConfig] = {}
    for logical in _LOGICAL_ROLES:
        rc = resolve_cascade(spec, role_defaults, logical)
        if logical == "host" and chassis is not None:
            rc = rc.model_copy(update={"nos": chassis.kind})
        profile = _profile_name(rc, logical)
        for role_name in expand_role(logical):
            defaults[NodeRole(role_name)] = profile
            if rc.qos is not None:
                qos_defaults[NodeRole(role_name)] = rc.qos
            if rc.counter_poll is not None:
                counter_poll_defaults[NodeRole(role_name)] = rc.counter_poll
            if rc.l2 is not None:
                try:
                    l2_defaults[NodeRole(role_name)] = rc.l2.resolved()
                except ValueError as exc:
                    raise ValueError(f"roles.{logical}: {exc}") from exc
    overrides: dict[str, NodeOverride] = {}
    node_role_map: dict[str, NodeRole] = {n.name: n.role for n in graph.nodes}
    # Per-node overrides from spec.nodes apply on ALL platforms now — fabric
    # node names are canonical (D7), so a `nodes:` key means the same thing
    # whether the platform is containerlab or physical.
    for node_key, _partial in spec.nodes.items():
        node_role = node_role_map.get(node_key)
        if node_role is None:
            raise ValueError(
                f"nodes override key {node_key!r} matches no node in the fabric graph; "
                f"valid: {sorted(node_role_map)!r}"
            )
        logical = _ROLE_TO_LOGICAL[node_role]
        rc = resolve_cascade(spec, role_defaults, logical, node_key)
        profile = _profile_name(rc, logical)
        node_defaults: dict[str, int | str] = {}
        if rc.mtu is not None:
            node_defaults["mtu"] = rc.mtu
        config_mode, config_source = _resolve_node_config(node_key, rc, spec_dir)
        overrides[node_key] = NodeOverride(
            profile=profile,
            defaults=node_defaults,
            config_mode=config_mode,
            config_source=config_source,
            qos=rc.qos,
            l2=_resolve_node_l2(rc, node_key),
            counter_poll=rc.counter_poll,
        )
    return RoleBinding(
        defaults=defaults,
        overrides=overrides,
        qos_defaults=qos_defaults,
        l2_defaults=l2_defaults,
        counter_poll_defaults=counter_poll_defaults,
    )


def _resolve_node_l2(rc: RoleConfig, node_key: str) -> L2Config | None:
    """The resolved l2 block for one `nodes:` tier override, or None.

    Names the offending node in the error so "l2 declared without `vlan`"
    (raised by `L2Config.resolved()`) doesn't escape anonymously — the
    role-loop counterpart wraps the same error with `roles.<logical>:`."""
    if rc.l2 is None:
        return None
    try:
        return rc.l2.resolved()
    except ValueError as exc:
        raise ValueError(f"nodes.{node_key}: {exc}") from exc


def _resolve_node_config(
    node_key: str, rc: RoleConfig, spec_dir: Path | None
) -> tuple[str, str | None]:
    """(config_mode, config_source) for a node's resolved RoleConfig.

    A verbatim config must record a `source`; if it also records the NOS it
    was authored for (`rc.config.nos`), that must match the node's resolved
    `rc.nos` — a silent mismatch would push, say, a Nokia SR Linux blob onto a
    SONiC node. `source` is resolved relative to the fabric spec file (the
    only path context the caller has) so downstream (topology_builder,
    containerlab_renderer) can treat `config_source` as build-ready, not a
    string that still needs a base directory in hand.
    """
    if rc.config is None or rc.config.mode != "verbatim":
        return "managed", None
    if not rc.config.source:
        raise ValueError(f"node {node_key!r} sets config.mode: verbatim but no config.source")
    if rc.config.nos is not None and rc.config.nos != rc.nos:
        raise ValueError(
            f"node {node_key!r} has a verbatim {rc.config.nos} config but resolves to "
            f"nos {rc.nos!r}; set the node's nos to {rc.config.nos!r}, re-import with "
            "--no-verbatim-config to drop the config, or re-author it"
        )
    source = (
        str((spec_dir / rc.config.source).resolve()) if spec_dir is not None else rc.config.source
    )
    return "verbatim", source


def _inventory_link_from_dict(c: dict[str, Any]) -> InventoryLink:
    return InventoryLink.model_validate(c)


def _kind_of(nos: str | None) -> str:
    return nos_registry.default_nos_registry().kind_for_nos_name(nos or "linux")


def _default_switch_kind(platform: str, role_defaults: PlatformRoleDefaults) -> str:
    """The inventory's default node kind: the platform's leaf NOS (else its
    spine NOS), resolved through the NOS definitions."""
    for role in ("leaf", "spine"):
        nos = role_defaults.for_role(role).nos
        if nos is not None:
            return _kind_of(nos)
    raise ValueError(
        f"platform {platform!r}: role_defaults name no nos for leaf or spine, so the "
        f"inventory has no default node kind; set `nos:` under role_defaults.leaf"
    )


def _node_kind(rc: RoleConfig, read_dirs: list[Path] | None) -> str:
    """The synthesized inventory `kind` for a switch node.

    When the role names a `profile` directly, `_merge_tier` clears `rc.nos`, so
    `_kind_of(rc.nos)` would wrongly yield 'linux'. Derive `kind` from the named
    DeviceProfile instead (the same profile the RoleBinding carries). Profile
    `kind` values share the gNMI-capability vocabulary, so callers can gate gNMI
    on the returned kind directly.
    """
    if rc.profile is not None:
        if read_dirs is None:
            raise ValueError(
                f"role names profile {rc.profile!r}, but resolve_inventory got no "
                f"read_dirs to load it. Pass read_dirs."
            )
        path = resolve_named("profiles", rc.profile, read_dirs)
        return DeviceProfile.model_validate(yaml.safe_load(path.read_text())).kind
    return _kind_of(rc.nos)


def _merge_cables(
    authored: list[dict[str, Any]], discovered: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Merge authored (site-file) cables with discovered cables, keyed on the
    `a` endpoint. A same-`a` entry with a different `b` in both is a physical
    contradiction — raise loudly rather than silently preferring one side.

    Authored-vs-authored duplicates are checked first (own error message
    naming the site file) so the "conflicts with discovered" message is only
    ever raised when a discovered entry is actually the other side of the
    conflict. Discovered-vs-discovered duplicates stay silent-last-wins (that
    file is tool-owned, out of scope here)."""

    def key(c: dict[str, Any]) -> tuple[tuple[str, ...]]:
        return (tuple(map(str, c["a"])),)

    authored_by_key: dict[tuple[tuple[str, ...]], dict[str, Any]] = {}
    for c in authored:
        k = key(c)
        prior = authored_by_key.get(k)
        if prior is not None and prior["b"] != c["b"]:
            raise ValueError(
                f"site file lists cable {c['a']} twice with different peers "
                f"({prior['b']} vs {c['b']})"
            )
        authored_by_key[k] = c

    merged: dict[tuple[tuple[str, ...]], dict[str, Any]] = {key(c): c for c in discovered}
    for k, c in authored_by_key.items():
        if k in merged and merged[k]["b"] != c["b"]:
            raise ValueError(
                f"authored cable {c['a']} → {c['b']} conflicts with discovered "
                f"{merged[k]['a']} → {merged[k]['b']}; fix the site file or re-run "
                f"'fabricgym fabric discover' (no silent precedence)"
            )
        merged[k] = c
    return list(merged.values())


def accepted_gnmi_block(node_name: str, kind: str, gnmi: GnmiSpec) -> dict[str, Any]:
    """A site node's ``gnmi:`` block as inventory data, when its kind is collected.

    A kind with no gNMI telemetry profile fails the build rather than having
    the block dropped: a setting that would do nothing is not accepted.
    The collector filters devices on
    the same profiles, so the two agree for every kind.
    """
    if nos_registry.default_nos_registry().telemetry_profile(kind) is None:
        raise ValueError(
            f"node '{node_name}': kind '{kind}' has no gNMI support; remove its gnmi: block"
        )
    return gnmi.to_config().model_dump(mode="json")


def resolve_inventory(
    spec: FabricSpec,
    site: SiteSpec,
    graph: ExpandedGraph,
    *,
    role_defaults: PlatformRoleDefaults,
    read_dirs: list[Path] | None = None,
    discovered: SiteDiscovered | None = None,
) -> PhysicalInventory | None:
    valid_fabric_names = {n.name for n in graph.nodes}

    if site.inventory is None:
        # No inventory: site.nodes still validate against fabric names (D7),
        # just with no bound host to suggest against a typo.
        _validate_site_node_keys(site, valid_fabric_names, bound_hosts={})
        return None

    inv = site.inventory

    # 1. Bind each role's site hosts onto the fabric nodes of that role.
    role_binds: dict[str, dict[str, HostBinding]] = {}
    bound_hosts: dict[str, str] = {}
    for field, role_enum, _logical in _ROLE_FIELDS:
        role_hosts = getattr(inv, field)
        if not role_hosts:
            continue
        fabric_nodes = [n.name for n in graph.nodes_by_role(role_enum)]
        bound = {
            k: HostBinding.of(v) for k, v in bind_inventory_hosts(role_hosts, fabric_nodes).items()
        }
        role_binds[field] = bound
        bound_hosts.update({k: hb.host for k, hb in bound.items()})

    # 2. Site `nodes:` key validation (fabric name canonical; suggest the
    # bound fabric name when the key looks like a host's first DNS label).
    _validate_site_node_keys(site, valid_fabric_names, bound_hosts=bound_hosts)

    # 3. Cable-plant: authored (site file) + discovered merged by `a` endpoint;
    # a same-`a` conflict with a different `b` on each side is a loud error
    # (no silent precedence — see `_merge_cables`).
    cache_vrf: dict[str, dict[str, str]] = dict(discovered.vrf) if discovered is not None else {}
    discovered_cables = list(discovered.cables) if discovered is not None else []
    effective_cables: list[dict[str, Any]] = _merge_cables(list(inv.cables), discovered_cables)
    if not effective_cables and inv.chassis is not None:
        raise ValueError(
            f"physical fabric {spec.fabric!r} has no cable plant — author "
            f"site inventory.cables or run 'fabricgym fabric discover {spec.fabric} "
            f"--site {site.site} --credentials <store>' first."
        )

    # 4. Synthesize InventoryNodes keyed by FABRIC node name (D7).
    nodes: dict[str, InventoryNode] = {}
    for field, role_enum, logical in _ROLE_FIELDS:
        bound_map = role_binds.get(field)
        if not bound_map:
            continue
        for fabric_name, hb in bound_map.items():
            rc = resolve_cascade(spec, role_defaults, logical, node_key=fabric_name)
            kind = _node_kind(rc, read_dirs)
            data: dict[str, Any] = {
                "role": role_enum.value,
                "host": hb.host,
                "kind": kind,
            }
            if hb.control_address is not None:
                data["control_address"] = hb.control_address
            site_node = site.nodes.get(fabric_name)
            credential_ref = site_node.credential_ref if site_node is not None else None
            if credential_ref is not None:
                data["credentials"] = credential_ref
            elif inv.credentials is not None:
                data["credentials"] = inv.credentials
            if rc.l1_speed_mode is not None:
                data["l1_speed_mode"] = rc.l1_speed_mode
            if site_node is not None and site_node.gnmi is not None:
                data["gnmi"] = accepted_gnmi_block(fabric_name, kind, site_node.gnmi)
            nodes[fabric_name] = InventoryNode.model_validate(data)

    # 5. Materialize emulator chassis ports into per-port ixos host nodes.
    chassis_ref: str | None = None
    port_to_key: dict[str, str] = {}
    if inv.chassis is not None:
        chassis = inv.chassis
        _assert_emulator_kind(chassis.kind)
        chassis_ref = _chassis_ref_name(chassis)
        chassis_host = chassis.host
        chassis_creds = chassis.credentials if chassis.credentials is not None else inv.credentials
        ixos_kind = _kind_of(chassis.kind)
        # Chassis ports have no fabric node name of their own, so only the
        # role tiers (defaults:, roles.host) can carry an L1 mode for them.
        # The host profile is forced from the chassis kind, so this is the
        # only spec-side way to override that profile's l1_speed_mode.
        host_l1_speed_mode = resolve_cascade(spec, role_defaults, "host").l1_speed_mode
        for c in effective_cables:
            for end in (c["a"], c["b"]):
                node_name, port_id = str(end[0]), str(end[1])
                if node_name == chassis_ref and port_id not in port_to_key:
                    key = f"{chassis_ref}-{port_id.replace('.', '-')}"
                    port_to_key[port_id] = key
                    node_data: dict[str, Any] = {
                        "role": "host",
                        "host": chassis_host,
                        "kind": ixos_kind,
                        "chassis": chassis_ref,
                        "ports": [port_id],
                    }
                    if chassis_creds is not None:
                        node_data["credentials"] = chassis_creds
                    if host_l1_speed_mode is not None:
                        node_data["l1_speed_mode"] = host_l1_speed_mode
                    nodes[key] = InventoryNode.model_validate(node_data)

    def _rewrite(end: Any) -> Any:
        node_name, port_id = str(end[0]), str(end[1])
        if chassis_ref is not None and node_name == chassis_ref:
            return [port_to_key[port_id], port_id]
        return end

    # Merge discovered host VRF maps onto the synthesized nodes.
    for node_key, vrf_map in cache_vrf.items():
        if node_key in nodes and vrf_map:
            nodes[node_key] = nodes[node_key].model_copy(update={"vrf_per_interface": vrf_map})

    links = [
        _inventory_link_from_dict({"a": _rewrite(c["a"]), "b": _rewrite(c["b"])})
        for c in effective_cables
    ]
    return PhysicalInventory(
        name=f"{spec.fabric}-inventory",
        defaults=InventoryDefaults.model_validate(
            {
                "kind": _default_switch_kind(site.where, role_defaults),
                **({"credentials": inv.credentials} if inv.credentials else {}),
            }
        ),
        nodes=nodes,
        links=links,
    )


def _validate_site_node_keys(
    site: SiteSpec, valid_fabric_names: set[str], *, bound_hosts: dict[str, str]
) -> None:
    if not site.nodes:
        return
    bad = set(site.nodes) - valid_fabric_names
    if not bad:
        return
    bad_key = sorted(bad)[0]
    hint = ""
    for fabric_name, host in bound_hosts.items():
        if host.split(".")[0] == bad_key:
            hint = f" (did you mean {fabric_name} → {host}?)"
            break
    raise ValueError(
        f"unknown node {bad_key!r} in site nodes: valid fabric node names are "
        f"{sorted(valid_fabric_names)!r}{hint}"
    )


def stamp_credentials(bound: BoundTopology, site: SiteSpec) -> BoundTopology:
    """Stamp the site's top-level `credentials:` label into the bound.

    Deploy copies ``bound.credentials`` into the deployed artifact and
    ``run`` loads the CredentialStore from there — without this stamp,
    every site-built fabric fails at run time with "no top-level
    credentials label" and forces --credentials on the command line.
    """
    if site.credentials is None:
        return bound
    if not isinstance(site.credentials, str):
        raise ValueError(
            "site credentials: must be a credentials-file label (string) "
            "resolved against fabric/credentials/; inline credential "
            "stores are not supported"
        )
    return bound.model_copy(update={"credentials": site.credentials})


def stamp_ssh_host(bound: BoundTopology, site: SiteSpec) -> BoundTopology:
    """Copy the site's `ssh_host` into the bound, for a deployer that needs one."""
    if site.ssh_host is None:
        return bound
    return bound.model_copy(update={"ssh_host": site.ssh_host})


def stamp_addressing_source(bound: BoundTopology, site: SiteSpec) -> BoundTopology:
    """Record the site's `addressing.mode` in the bound, when it sets one.

    Build already used it in place of the platform's `source`; recording it
    lets deploy, drift and lint use the same source without re-resolving the
    site. Unset stays unset, so the platform's `source` applies and bounds
    built without a site mode keep their content hash.
    """
    if site.addressing is None or site.addressing.mode is None:
        return bound
    return bound.model_copy(update={"addressing_source": site.addressing.mode})


def stamp_plugins(bound: BoundTopology, site: SiteSpec) -> BoundTopology:
    """Copy the site's `plugins:` block and its directory into the bound.

    Deploy carries both into the deployed topology; a methodology reads them
    through `Target.plugin_settings`.
    """
    if not site.plugins:
        return bound
    source_dir = site.source_dir
    return bound.model_copy(
        update={
            "plugins": site.plugins,
            "site_dir": None if source_dir is None else str(source_dir),
        }
    )


def stamp_convergence(bound: BoundTopology, site: SiteSpec) -> BoundTopology:
    """Resolve per-node convergence policy: node override > site level > 'permissive'.

    Also stamps `initial_config:` (a supplied first-deploy baseline) as an
    absolute path: it's authored relative to the site file, and deploy only
    ever sees the bound.
    """
    site_default = site.convergence or "permissive"
    new_nodes = []
    for node in bound.nodes:
        override = site.nodes.get(node.name)
        policy = override.convergence if override and override.convergence else site_default
        update: dict[str, Any] = {"convergence": policy}
        if override and override.initial_config:
            base = site.source_dir or Path.cwd()
            update["initial_config"] = str((base / override.initial_config).resolve())
        new_nodes.append(node.model_copy(update=update))
    return bound.model_copy(update={"nodes": new_nodes})


@dataclass(frozen=True)
class ResolvedSpec:
    name: str
    template_defn: TemplateDefinition
    params: dict[str, int]
    role_binding: RoleBinding
    platform_name: str
    platform_mapping: PlatformMapping
    inventory: PhysicalInventory | None
    binding_label: str | None
    link_addresses: list[LinkAddressSpec]


def resolve_spec_model(spec_path: Path) -> FabricSpec:
    """Parse + validate a FabricSpec from disk (stem must match the fabric name)."""
    spec = FabricSpec.model_validate(yaml.safe_load(spec_path.read_text()))
    if spec.fabric != spec_path.stem:
        raise ValueError(f"fabric name {spec.fabric!r} must match file stem {spec_path.stem!r}")
    return spec


def resolve_template_and_graph(spec: FabricSpec) -> tuple[TemplateDefinition, ExpandedGraph]:
    """Resolve a FabricSpec's topology into its (TemplateDefinition, ExpandedGraph).

    Shared by `resolve_spec` and any caller (e.g. `fabric discover`) that needs
    the fabric's materialized graph before it has a SiteSpec in hand.
    """
    if spec.topology == "explicit":
        if spec.graph is None:
            raise ValueError("topology: explicit requires a `graph:` block")
        if spec.size:
            raise ValueError(f"topology: explicit takes no `size:` params (got {spec.size!r})")
        from fabricgym._domain.fabric.templates.explicit import explicit_template_definition

        template_defn = explicit_template_definition(spec.graph.to_expanded_graph())
    else:
        if spec.graph is not None:
            raise ValueError(
                f"`graph:` is only valid for topology: explicit, not {spec.topology!r}"
            )
        from fabricgym._domain.fabric.templates.registry import (
            default_registry as template_registry,
        )

        template_registry.discover_plugins()
        template_defn = template_registry.get(spec.topology)
    graph = template_defn.template_factory().expand(**spec.size)
    return template_defn, graph


def with_nos_kind_mappings(data: Any) -> Any:
    """Raw platform-file data with the installed NOS definitions' kind mappings
    for its platform's deployer underneath the file's own.

    A definition's mappings are keyed by deployer, not by the file's ``name``
    (a lab's label for the file): a copy of ``containerlab.yaml`` renamed
    ``my-lab`` still deploys through containerlab and gets its mappings. The
    deployer is resolved as `PlatformMapping.deployer_name` resolves it: the
    file's ``deployer:``, else `default_deployer_for` its name.

    The file's entry for a kind replaces a definition's whole, so a lab's
    platform file can still override an image. Non-dict data passes through
    for validation to report.
    """
    if not isinstance(data, dict):
        return data
    own = data.get("kind_mappings")
    if own is not None and not isinstance(own, dict):
        return data
    deployer = data.get("deployer") or default_deployer_for(str(data.get("name")))
    contributed = nos_registry.default_nos_registry().kind_mappings_for(str(deployer))
    return {**data, "kind_mappings": {**contributed, **(own or {})}}


def _mapping_error_details(exc: ValidationError, raw: Any, name: str) -> str:
    """A platform file's validation errors, one line each. An error inside a
    kind mapping also names the platform and where the mapping came from: the
    file itself, or the NOS plugin that contributed it."""
    own = raw.get("kind_mappings") if isinstance(raw, dict) else None
    deployer = ""
    if isinstance(raw, dict):
        deployer = str(raw.get("deployer") or default_deployer_for(str(raw.get("name"))))
    parts = []
    for e in exc.errors():
        loc = e["loc"]
        text = (".".join(str(p) for p in loc) + ": " if loc else "") + e["msg"].removeprefix(
            "Value error, "
        )
        if len(loc) >= 2 and loc[0] == "kind_mappings":
            kind = str(loc[1])
            if isinstance(own, dict) and kind in own:
                origin = "the platform file"
            else:
                plugins = [
                    d.qualified_name
                    for d in nos_registry.default_nos_registry().definitions()
                    if kind in d.kind_mappings.get(deployer, {})
                ]
                origin = f"NOS plugin {', '.join(plugins)}" if plugins else "the platform file"
            text += f" (kind '{kind}' on platform '{name}', from {origin})"
        parts.append(text)
    return "; ".join(parts)


def load_platform_mapping(where: str, read_dirs: list[Path]) -> PlatformMapping:
    """Resolve and parse the platform file a site's `where:` names.

    Its `kind_mappings` are the file's own entries over the installed NOS
    definitions' (`with_nos_kind_mappings`). Raises
    FabricNameNotFound/FabricNameConflict from resolution, and a ValueError
    naming the file when the merged data does not validate; for an invalid
    kind mapping it also names the kind, the platform and the file or NOS
    plugin that supplied the mapping.
    """
    path = resolve_named("platforms", where, read_dirs)
    raw = yaml.safe_load(path.read_text())
    try:
        return PlatformMapping.model_validate(with_nos_kind_mappings(raw))
    except ValidationError as exc:
        details = _mapping_error_details(exc, raw, where)
        raise ValueError(f"platform file {path} is invalid: {details}") from None


# Config methods that reach a node only through its kind's driver.
_DRIVER_CONFIG_METHODS = frozenset({"ssh"})


def _configures_through_driver(kind: str, platform: PlatformMapping) -> bool:
    """Whether `platform` configures a `kind` node through its driver: the
    kind's own mapping says so, or, for a kind the platform does not map,
    every mapping the platform has does (the physical platforms)."""
    mapping = platform.kind_mappings.get(kind)
    if mapping is not None:
        return mapping.config_method in _DRIVER_CONFIG_METHODS
    # "none" is a mapping that configures nothing (a chassis); it neither
    # makes a platform driver-configured nor stops it being one.
    methods = {m.config_method for m in platform.kind_mappings.values()} - {"none"}
    return bool(methods) and methods <= _DRIVER_CONFIG_METHODS


def check_kinds_buildable(kinds: Iterable[str], platform: PlatformMapping) -> None:
    """Refuse, at build, a kind no installed NOS plugin serves, and a kind
    without a driver on a platform that configures nodes through one.

    Raises UnknownNosKind (a ValueError) naming the kind and the installed
    NOS plugins, or ValueError naming the kind and platform.
    """
    registry = nos_registry.default_nos_registry()
    for kind in kinds:
        defn = registry.definition_for_kind(kind)
        if defn.driver is None and _configures_through_driver(kind, platform):
            raise ValueError(
                f"kind '{kind}' has no driver; platform '{platform.name}' configures "
                f"nodes through one"
            )


def _check_cascade_kinds(
    spec: FabricSpec, site: SiteSpec, graph: ExpandedGraph, platform: PlatformMapping
) -> None:
    """`check_kinds_buildable` for every `nos:` the role cascade resolves to,
    before a profile is picked for it (a typo'd `nos:` would otherwise fail
    as "no shipped profile"). A role naming a `profile:` is checked on the
    bound; a chassis-backed host role by the emulator gate."""
    chassis = site.inventory.chassis if site.inventory is not None else None
    tiers: list[tuple[str, str | None]] = [(logical, None) for logical in _LOGICAL_ROLES]
    roles = {n.name: n.role for n in graph.nodes}
    tiers += [(_ROLE_TO_LOGICAL[roles[key]], key) for key in spec.nodes]
    for logical, node_key in tiers:
        if logical == "host" and chassis is not None:
            continue
        rc = resolve_cascade(spec, platform.role_defaults, logical, node_key)
        if rc.profile is None:
            check_kinds_buildable([_kind_of(rc.nos)], platform)


def resolve_spec(
    spec_path: Path,
    *,
    site: SiteSpec,
    read_dirs: list[Path],
    discovered: SiteDiscovered | None = None,
) -> ResolvedSpec:
    spec = resolve_spec_model(spec_path)

    template_defn, graph = resolve_template_and_graph(spec)

    platform_mapping = load_platform_mapping(site.where, read_dirs)

    addressing_overlay: dict[str, Any] = platform_mapping.addressing.model_dump(
        mode="json", exclude_unset=True
    )
    if spec.addressing is not None:
        addressing_overlay.update(
            spec.addressing.model_dump(mode="json", exclude_none=True, exclude={"links"})
        )
    if site.addressing is not None:
        if site.addressing.mode is not None:
            addressing_overlay["source"] = site.addressing.mode
    platform_mapping = platform_mapping.model_copy(
        update={"addressing": platform_mapping.addressing.model_validate(addressing_overlay)}
    )

    # Fabric `nodes:` override keys validate against the materialized graph
    # node names — always (D7: fabric names are canonical on every platform).
    valid_fabric_names = {n.name for n in graph.nodes}
    if spec.nodes:
        bad = set(spec.nodes) - valid_fabric_names
        if bad:
            raise ValueError(
                f"nodes override key(s) {sorted(bad)!r} match no materialized node; "
                f"valid: {sorted(valid_fabric_names)!r}"
            )
    _check_cascade_kinds(spec, site, graph, platform_mapping)

    return ResolvedSpec(
        name=spec.fabric,
        template_defn=template_defn,
        params=dict(spec.size),
        role_binding=resolve_binding(
            spec,
            site,
            graph,
            role_defaults=platform_mapping.role_defaults,
            spec_dir=spec_path.parent,
        ),
        platform_name=site.where,
        platform_mapping=platform_mapping,
        inventory=resolve_inventory(
            spec,
            site,
            graph,
            role_defaults=platform_mapping.role_defaults,
            read_dirs=read_dirs,
            discovered=discovered,
        ),
        binding_label=None,
        link_addresses=spec.addressing.links if spec.addressing is not None else [],
    )
