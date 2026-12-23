"""LLDP-based cable discovery.

`discover_for_inventory(inventory, credentials)` — known-node-set discovery
used by `fabricgym fabric discover`. SSHes only into hosts declared in
the inventory; LLDP entries to peers outside the inventory are filtered
out, which naturally drops mgmt-network neighbors, host-side LLDP, and
stale entries. Asymmetric entries (A sees B but B doesn't see A) are
dropped with a structured warning.
"""

from __future__ import annotations

import logging
from typing import Any

import structlog

from fabricgym._domain.fabric.credentials import SSHCapableCredential
from fabricgym._domain.fabric.inventory import InventoryLink, PhysicalInventory
from fabricgym._domain.fabric.site import is_ip_literal
from fabricgym._infrastructure.fabric.nos_adapter import NOSAdapter, PeerInfo, get_adapter

logger = structlog.get_logger(__name__)
_stdlib_logger = logging.getLogger(__name__)

_ALLOWED_SUBTYPES = {"ifname", "local"}


def _probe_node_lldp(
    host: str, credential: SSHCapableCredential | None, adapter: NOSAdapter
) -> dict[str, PeerInfo]:
    """SSH to *host* and probe LLDP via *adapter*. Returns {local_iface: PeerInfo}.

    *credential* is required for real SSH connections. When tests patch this
    function entirely, the credential value is never inspected here.
    """
    if credential is None:
        raise ValueError(f"No credential available for host '{host}'")
    executor = adapter.open_session(host=host, credential=credential, vrf=None)
    return adapter.discover_peer_topology(executor)


def _probe_node_aliases(
    host: str, credential: SSHCapableCredential | None, adapter: NOSAdapter
) -> dict[str, str]:
    """SSH to *host* and read its ``{advertised LLDP port id: interface}`` aliases."""
    if credential is None:
        raise ValueError(f"No credential available for host '{host}'")
    executor = adapter.open_session(host=host, credential=credential, vrf=None)
    return adapter.discover_port_aliases(executor)


def _translate_peer_aliases(
    inventory: PhysicalInventory,
    raw_per_node: dict[str, dict[str, PeerInfo]],
    aliases: dict[str, dict[str, str]],
) -> dict[str, dict[str, PeerInfo]]:
    """Rewrite each neighbor's reported port id to the far node's interface name.

    The far node is the inventory node the neighbor's sysname resolves to; its
    own alias map does the translation. Unresolved neighbors and port ids that
    are not aliases pass through unchanged.
    """
    translated: dict[str, dict[str, PeerInfo]] = {}
    for src_key, peer_map in raw_per_node.items():
        out: dict[str, PeerInfo] = {}
        for local_iface, peer in peer_map.items():
            far_key = _resolve_peer_to_inventory_key(inventory, peer.sysname, peer.port_id)
            name = aliases.get(far_key, {}).get(peer.port_id) if far_key else None
            out[local_iface] = peer.model_copy(update={"port_id": name}) if name else peer
        translated[src_key] = out
    return translated


def _resolve_peer_to_inventory_key(
    inventory: PhysicalInventory, sysname: str, port_id: str
) -> str | None:
    """Resolve an LLDP peer (sysname + port_id) to an inventory node key.

    Direct match: sysname matches the first DNS label of a (non-chassis) node's
                  `host` (D7: inventory keys are fabric node names, e.g.
                  "leaf1" — they are never derived from the switch's real
                  hostname, so the LLDP-reported sysname must be resolved via
                  `host`, not compared to the key directly). If more than one
                  non-chassis node's host shares that first DNS label, the
                  match is ambiguous and raises `ValueError` rather than
                  silently picking one (routine now that the `hosts` role
                  can bind several fabric nodes to the same physical
                  machine).
    Chassis match: sysname matches the first DNS label of some chassis-sibling
                   group's shared host; pick the sibling whose ports list
                   contains port_id.
    No match: return None (caller filters out).
    """
    # Direct match: sysname is the first DNS label of a plain node's host.
    # Collect *all* matches so an ambiguous first-label collision (two
    # distinct hosts sharing "leaf-a" as their first DNS label, or several
    # fabric nodes bound to the same physical machine) fails loudly instead
    # of silently resolving to whichever node happens to come first in
    # dict-iteration order.
    direct_matches = [
        key
        for key, node in inventory.nodes.items()
        if not node.chassis and node.host.split(".", 1)[0].lower() == sysname.lower()
    ]
    if len(direct_matches) > 1:
        colliding = ", ".join(
            f"{key!r} (host={inventory.nodes[key].host!r})" for key in direct_matches
        )
        raise ValueError(
            f"Ambiguous LLDP peer match: sysname {sysname!r} matches the first "
            f"DNS label of {len(direct_matches)} inventory nodes: {colliding}. "
            "Refusing to guess which fabric node this cable belongs to. "
            "Disambiguate by giving the nodes distinct first DNS labels, or by "
            "authoring this cable explicitly in the site file instead of "
            "relying on LLDP auto-discovery for it."
        )
    if direct_matches:
        return direct_matches[0]
    # Chassis match: group nodes by chassis tag, find one whose siblings' shared
    # host's first DNS label equals sysname (case-insensitive).
    by_chassis: dict[str, list[str]] = {}
    for key, node in inventory.nodes.items():
        if node.chassis:
            by_chassis.setdefault(node.chassis, []).append(key)
    for chassis_keys in by_chassis.values():
        first_sibling = inventory.nodes[chassis_keys[0]]
        host_first_label = first_sibling.host.split(".", 1)[0].lower()
        if host_first_label != sysname.lower():
            continue
        # Sysname matched. Find the sibling whose ports list contains port_id.
        for key in chassis_keys:
            node = inventory.nodes[key]
            if node.ports and port_id in node.ports:
                return key
        # Sysname matched but no sibling owns this port — log a warning and
        # leave unresolved.
        logger.warning(
            "cable_discovery_chassis_port_not_owned",
            chassis_sysname=sysname,
            port_id=port_id,
            chassis_siblings=chassis_keys,
        )
        return None
    return None


def probe_all_lldp(
    inventory: PhysicalInventory,
    credentials: Any,
) -> dict[str, dict[str, PeerInfo]]:
    """SSH+LLDP-probe every non-ixos node in *inventory*.

    Returns ``{inventory_key: {local_iface: PeerInfo}}``, each neighbor's
    ``port_id`` translated from an advertised alias to the far node's
    interface name (``NOSAdapter.discover_port_aliases``). ixos nodes (AresONE
    chassis ports) get an empty map — their LLDP is observed via leaf-side
    peer entries, not by SSHing into the chassis.

    Raises RuntimeError if any probe fails, to avoid downstream code from
    operating on a partial cable plant.
    """
    nodes = inventory.nodes
    raw_per_node: dict[str, dict[str, PeerInfo]] = {}
    aliases: dict[str, dict[str, str]] = {}
    probe_failures: dict[str, str] = {}
    for key, node in nodes.items():
        kind = inventory.kind_for(key)
        if kind == "ixos":
            raw_per_node[key] = {}
            continue
        adapter = get_adapter(kind)
        cred_ref = inventory.credentials_for(key)
        if cred_ref not in credentials:
            probe_failures[key] = (
                f"credential '{cred_ref}' (resolved from inventory cascade) "
                "is not in the credential store"
            )
            raw_per_node[key] = {}
            continue
        cred = credentials[cred_ref]
        try:
            target = node.control_address or node.host
            raw_per_node[key] = _probe_node_lldp(target, cred, adapter)
            aliases[key] = _probe_node_aliases(target, cred, adapter)
        except Exception as exc:
            logger.warning("cable_discovery_probe_failed", node=key, host=node.host, error=str(exc))
            probe_failures[key] = str(exc)
            raw_per_node[key] = {}

    if probe_failures:
        summary = "\n".join(
            f"  - {k} ({nodes[k].control_address or nodes[k].host}): {err}"
            for k, err in probe_failures.items()
        )
        raise RuntimeError(
            f"cable discovery failed for {len(probe_failures)} of {len(nodes)} node(s); "
            f"refusing to overwrite inventory with partial data:\n{summary}\n\n"
            "Fix the failing probes and rerun, or skip the run entirely to keep "
            "the existing cable plant."
        )

    return _translate_peer_aliases(inventory, raw_per_node, aliases)


def observed_chassis_ports(
    raw_per_node: dict[str, dict[str, PeerInfo]],
) -> dict[str, set[str]]:
    """Aggregate LLDP peers by chassis-side sysname (first DNS label, lower).

    Returns ``{sysname_lower: {port_id, ...}}``. Used to drive `node_groups`
    expansion: each group's chassis host's first DNS label keys into this
    map, and the resulting port set becomes the group's materialized ports.
    """
    by_sysname: dict[str, set[str]] = {}
    for peer_map in raw_per_node.values():
        for peer in peer_map.values():
            by_sysname.setdefault(peer.sysname.lower(), set()).add(peer.port_id)
    return by_sysname


def resolve_to_links(
    inventory: PhysicalInventory,
    raw_per_node: dict[str, dict[str, PeerInfo]],
) -> list[InventoryLink]:
    """Resolve raw LLDP peer maps against *inventory* into a symmetric cable list.

    Drops entries whose peer sysname doesn't resolve to an inventory key,
    naming them in one warning; raises ValueError when neighbors were seen
    and none resolved (see ``_report_unmatched``). Drops asymmetric entries (logged at WARNING) unless the unreporting side
    is kind=ixos. Each undirected cable appears exactly once; endpoints are
    ordered by `(a_node, a_port)` < `(b_node, b_port)`.
    """
    # 2. resolve peers (direct sysname-matches and chassis-sibling lookups);
    # drop entries that don't resolve to any inventory node.
    filtered: dict[str, dict[str, PeerInfo]] = {}
    unmatched: dict[str, list[str]] = {}  # peer sysname -> ["src:local_iface", ...]
    for src_key, peer_map in raw_per_node.items():
        kept: dict[str, PeerInfo] = {}
        for local_iface, peer in peer_map.items():
            resolved_key = _resolve_peer_to_inventory_key(inventory, peer.sysname, peer.port_id)
            if resolved_key is None:
                unmatched.setdefault(peer.sysname, []).append(f"{src_key}:{local_iface}")
                continue
            # Replace sysname with the resolved inventory key so symmetry
            # check + cable assembly use a consistent identifier.
            kept[local_iface] = peer.model_copy(update={"sysname": resolved_key})
        filtered[src_key] = kept

    # 2b. enforce subtype on inventory peers — mac-typed fabric peers are a misconfiguration
    for src_key, peer_map in filtered.items():
        for local_iface, peer in peer_map.items():
            if peer.port_id_subtype not in _ALLOWED_SUBTYPES:
                raise ValueError(
                    f"Peer '{peer.sysname}' on {src_key}:{local_iface} advertised "
                    f"LLDP PortID subtype '{peer.port_id_subtype}'; fabricgym requires "
                    "subtype 'ifname' or 'local' on fabric peers. Fix on peer:\n"
                    "  edit /etc/lldpd.conf, set `configure lldp portidsubtype ifname`\n"
                    "  sudo systemctl restart lldpd"
                )

    # 3. cross-check symmetry; collect symmetric directed pairs.
    # Exception: kind=ixos peers cannot report LLDP via fabricgym, so accept
    # one-sided entries when the unreporting side is kind=ixos.
    directed: list[tuple[tuple[str, str], tuple[str, str]]] = []
    asymmetric: list[str] = []
    for src_key, peer_map in filtered.items():
        for local_iface, peer in peer_map.items():
            peer_key = peer.sysname  # already resolved to inventory key in step 2
            peer_local_iface = peer.port_id
            reverse_map = filtered.get(peer_key, {})
            reverse_peer = reverse_map.get(peer_local_iface)
            peer_kind = inventory.kind_for(peer_key) if peer_key in inventory.nodes else None
            if reverse_peer is None or reverse_peer.sysname != src_key:
                if peer_kind == "ixos":
                    # Expected: AresONE chassis doesn't surface LLDP via
                    # fabricgym. The leaf-side report is authoritative.
                    directed.append(((src_key, local_iface), (peer_key, peer_local_iface)))
                    continue
                msg = (
                    f"cable_discovery_asymmetric_entry_dropped "
                    f"src={src_key} local_iface={local_iface} "
                    f"peer={peer_key} peer_iface={peer_local_iface}"
                )
                asymmetric.append(f"{src_key}:{local_iface} -> {peer_key}:{peer_local_iface}")
                logger.warning(
                    "cable_discovery_asymmetric_entry_dropped",
                    src=src_key,
                    local_iface=local_iface,
                    peer=peer_key,
                    peer_iface=peer_local_iface,
                )
                _stdlib_logger.warning(msg)
                continue
            directed.append(((src_key, local_iface), (peer_key, peer_local_iface)))

    # 4. dedupe directed pairs into undirected canonical-ordered cables
    seen: set[frozenset[tuple[str, str]]] = set()
    links: list[InventoryLink] = []
    for end_a, end_b in directed:
        cable_key: frozenset[tuple[str, str]] = frozenset({end_a, end_b})
        if cable_key in seen:
            continue
        seen.add(cable_key)
        if end_a < end_b:
            links.append(InventoryLink(a=end_a, b=end_b))
        else:
            links.append(InventoryLink(a=end_b, b=end_a))
    links.sort(key=lambda lk: (lk.a, lk.b))
    _report_unmatched(inventory, unmatched, matched_any=any(filtered.values()))
    if not links and asymmetric:
        raise ValueError(
            "LLDP neighbors matched inventory nodes, but no cable was confirmed from "
            f"both ends; every entry was dropped as asymmetric: {'; '.join(asymmetric)}. "
            "Check that each far end reports the port named here (an LLDP port id the "
            "far switch does not map to an interface name will never pair). "
            "No cable plant was recorded."
        )
    return links


def _report_unmatched(
    inventory: PhysicalInventory, unmatched: dict[str, list[str]], *, matched_any: bool
) -> None:
    """Name the LLDP neighbors that resolved to no inventory node.

    Filtering them is intended (a mgmt switch, hosts outside the inventory),
    but never silent: one grouped warning when some neighbors matched, and a
    ValueError when neighbors were seen and none matched, since an empty
    cable plant recorded from that would hide a broken binding.
    """
    if not unmatched:
        return
    detail = "; ".join(
        f"{sysname!r} on {', '.join(ports)}" for sysname, ports in sorted(unmatched.items())
    )
    if matched_any:
        msg = f"LLDP neighbors not in the inventory, ignored: {detail}"
        logger.warning("cable_discovery_peers_not_in_inventory", peers=detail)
        _stdlib_logger.warning(msg)
        return
    hint = (
        "Discovery matches each neighbor's LLDP system name against the first DNS "
        "label of an inventory host. Give each switch a unique hostname that matches "
        "its inventory entry"
    )
    if any(is_ip_literal(node.host) for node in inventory.nodes.values()):
        hint += (
            "; a host bound by bare IP has no name to match, so bind it as "
            "{name, ip} (name = the switch's hostname, ip = the address to dial)"
        )
    raise ValueError(
        "LLDP saw neighbors on the inventory's switches but none resolved to an "
        f"inventory node: {detail}. {hint}. No cable plant was recorded."
    )


def discover_for_inventory(
    inventory: PhysicalInventory,
    credentials: Any,
) -> list[InventoryLink]:
    """Probe every node in *inventory* via SSH+LLDP and return the symmetric cable list.

    Drops any LLDP entry whose peer sysname is not a key in the inventory, with a
    warning naming them; raises ValueError when neighbors were seen and none
    matched, rather than return an empty cable plant. Drops asymmetric entries (logged at WARNING level). Each undirected cable appears
    exactly once; endpoints ordered by `(a_node, a_port)` < `(b_node, b_port)`.

    *credentials* must be index-accessible by `credential_ref` (returns a
    `Credential`); fabricgym's `CredentialStore` satisfies this. Kind and
    credentials are resolved through the inventory cascade (per-node → defaults).
    """
    return resolve_to_links(inventory, probe_all_lldp(inventory, credentials))
