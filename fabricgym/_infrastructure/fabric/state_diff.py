"""Ownership-scoped desired-vs-live diff. Pure — no executor IO.

Rules (docs/site/contributing/design/desired-state-deploy.md#diff): owned-and-absent -> create; owned-and-different ->
conflict (or a `modify` op with `before` recorded when force=True);
owned-and-equal -> nothing. Live state is fetched scoped by the adapters,
so nothing outside the ownership set can ever appear here as "extra".
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from fabricgym._domain.fabric.desired import (
    LiveNodeState,
    LiveRouterInterface,
    MergeOp,
    NodeDesiredState,
    StateConflict,
    StateDiff,
)


def _cidr(ip: str | None, prefix: int | None) -> str:
    return f"{ip}/{prefix}" if ip is not None and prefix is not None else "absent"


def _rif_before(rif: LiveRouterInterface) -> str:
    return json.dumps({"fields": rif.fields, "cidrs": rif.cidrs}, sort_keys=True)


def _bundle_ops(
    desired: NodeDesiredState, live: LiveNodeState, bundle_of: dict[str, str]
) -> list[MergeOp]:
    """Ops that put each desired bundle in place on an already-resolved name.

    Decision 4: nothing here is a conflict; every removal or overwrite is a
    journaled op, restored at teardown. Emitted in apply order (a driver
    planner may still order by table): member ports' VLAN memberships out, the
    reused bundle's IPs out, members leaving bundles, the bundle itself,
    members joining.
    """
    member_vlans: list[MergeOp] = []
    interfaces: list[MergeOp] = []
    leaving: list[MergeOp] = []
    bundles: list[MergeOp] = []
    joining: list[MergeOp] = []

    def leave(bundle: str, port: str) -> None:
        leaving.append(
            MergeOp(
                kind="delete",
                table="bundle_member",
                key=f"{bundle}|{port}",
                before=bundle,
                after="absent",
            )
        )

    for want in desired.bundles:
        # A bundle member's own VLAN and IP config is removed first: some
        # NOSes refuse it, others leave it inert. Every membership of a
        # member port goes, ours included (journaled, restored).
        for port in want.members:
            for m in live.port_vlans.get(port, []):
                member_vlans.append(
                    MergeOp(
                        kind="delete",
                        table="vlan_member",
                        key=f"{m.vlan}|{port}",
                        before="tagged" if m.tagged else "untagged",
                        after="absent",
                    )
                )

        owned = {"admin_status": "up" if want.admin_up else "down"}
        if want.mtu is not None:
            owned = {"mtu": str(want.mtu), **owned}
        have = live.bundles.get(want.name)
        if have is None:
            bundles.append(
                MergeOp(kind="create", table="bundle", key=want.name, after=json.dumps(owned))
            )
        else:
            # Reused bundle: only the fields core sets are compared; any
            # other field (min_links, fast_rate, ...) is never in an op.
            for field, value in owned.items():
                before = have.fields.get(field, "absent")
                if before != value:
                    bundles.append(
                        MergeOp(
                            kind="modify",
                            table="bundle",
                            key=f"{want.name}|{field}",
                            before=before,
                            after=value,
                        )
                    )
            if have.interface is not None:
                interfaces.append(
                    MergeOp(
                        kind="delete",
                        table="bundle_interface",
                        key=want.name,
                        before=_rif_before(have.interface),
                        after="absent",
                    )
                )
            # Members that are none of our ports leave (a port of another of
            # our bundles leaves via the move below).
            for port in have.members:
                if port not in bundle_of:
                    leave(want.name, port)

        for port in want.members:
            current = live.port_bundles.get(port)
            if current == want.name:
                continue
            if current is not None:
                leave(current, port)
            joining.append(
                MergeOp(
                    kind="create",
                    table="bundle_member",
                    key=f"{want.name}|{port}",
                    after="present",
                )
            )

    return member_vlans + interfaces + leaving + bundles + joining


def driver_overlays(
    adapter: Any, desired: NodeDesiredState
) -> dict[str, dict[str, dict[str, Any]]]:
    """Collect the driver's named overlays for a node, dropping absent ones.

    Both methods are required of every desired-state driver (`NOSAdapter`):
    one without the support returns None, as for a node that asks for none.
    """
    named = {
        "qos": adapter.qos_overlay(desired),
        "counter_poll": adapter.counter_poll_overlay(desired),
    }
    return {table: overlay for table, overlay in named.items() if overlay is not None}


def compute_state_diff(
    desired: NodeDesiredState,
    live: LiveNodeState,
    *,
    force: bool = False,
    overlays: Mapping[str, Mapping[str, dict[str, Any]]] | None = None,
) -> StateDiff:
    ops: list[MergeOp] = []
    conflicts: list[StateConflict] = []

    def emit(table: str, key: str, live_val: str, desired_val: str) -> None:
        """Route one mismatch: absent->create, different->conflict|modify."""
        if live_val == desired_val:
            return
        if live_val == "absent":
            ops.append(MergeOp(kind="create", table=table, key=key, after=desired_val))  # type: ignore[arg-type]
        elif force:
            ops.append(
                MergeOp(kind="modify", table=table, key=key, before=live_val, after=desired_val)  # type: ignore[arg-type]
            )
        else:
            conflicts.append(
                StateConflict(
                    node=desired.node,
                    object=f"{table} {key}",
                    live=live_val,
                    desired=desired_val,
                )
            )

    # A port already in its resolved bundle takes the bundle's MTU (some
    # NOSes refuse an MTU change on a member), so only a port not yet in it
    # gets an MTU set before joining: the bundle's, since some NOSes add a
    # member only when its MTU equals the bundle's.
    bundle_of = {p: b.name for b in desired.bundles for p in b.members}
    bundle_mtu = {p: b.mtu for b in desired.bundles for p in b.members}
    joined = {p for p, name in bundle_of.items() if live.port_bundles.get(p) == name}

    # Interfaces: ip, mtu, admin
    for want in desired.interfaces:
        have = live.interfaces.get(want.name)
        if want.ip is not None:
            emit(
                "interface_ip",
                want.name,
                _cidr(have.ip, have.prefix_len) if have else "absent",
                _cidr(want.ip, want.prefix_len),
            )
        want_mtu = bundle_mtu.get(want.name, want.mtu)
        if want_mtu is not None and want.name not in joined:
            emit(
                "interface_mtu",
                want.name,
                str(have.mtu) if have and have.mtu is not None else "absent",
                str(want_mtu),
            )
        if have is not None and have.admin_up != want.admin_up:
            emit(
                "interface_admin",
                want.name,
                "up" if have.admin_up else "down",
                "up" if want.admin_up else "down",
            )

    # VLANs (existence only)
    live_vlans = set(live.vlans)
    for vid in desired.vlans:
        if vid not in live_vlans:
            ops.append(MergeOp(kind="create", table="vlan", key=str(vid), after="present"))

    # A member port's stale router interface: a VLAN member port leaves
    # routed mode first (refused on some NOSes, ignored on others), so
    # remove it first (journaled in `before`, restored on teardown). A port the spec also addresses owns
    # its INTERFACE entry and is left alone.
    # Bundle member ports follow the same rule (a bundle member may not be a
    # router interface either).
    addressed = {i.name for i in desired.interfaces if i.ip is not None}
    l2_ports = [m.port for m in desired.vlan_members] + list(bundle_of)
    for port in dict.fromkeys(l2_ports):
        rif = live.router_interfaces.get(port)
        if rif is None or port in addressed:
            continue
        ops.append(
            MergeOp(
                kind="delete",
                table="router_interface",
                key=port,
                before=_rif_before(rif),
                after="absent",
            )
        )

    ops.extend(_bundle_ops(desired, live, bundle_of))

    # VLAN membership per (vlan, port) pair
    live_members = {(m.vlan, m.port): m.tagged for m in live.vlan_members}
    for member in desired.vlan_members:
        key = f"{member.vlan}|{member.port}"
        pair = (member.vlan, member.port)
        want_mode = "tagged" if member.tagged else "untagged"
        if pair not in live_members:
            emit("vlan_member", key, "absent", want_mode)
        else:
            have_mode = "tagged" if live_members[pair] else "untagged"
            emit("vlan_member", key, have_mode, want_mode)

    # SVIs
    live_svis = {s.vlan: s for s in live.svis}
    for svi in desired.svis:
        have_svi = live_svis.get(svi.vlan)
        emit(
            "svi",
            f"Vlan{svi.vlan}",
            _cidr(have_svi.ip, have_svi.prefix_len) if have_svi else "absent",
            _cidr(svi.ip, svi.prefix_len),
        )

    # Driver overlays (QoS, ...): per driver-owned native key, one op table
    # per overlay. Values compared as canonical JSON so dict ordering never
    # causes phantom diffs.
    for table, overlay in (overlays or {}).items():
        live_fields = live.overlay_live(table)
        for flat_key, want_fields in overlay.items():
            have_fields = live_fields.get(flat_key)
            want_json = json.dumps(want_fields, sort_keys=True)
            have_json = (
                json.dumps(have_fields, sort_keys=True) if have_fields is not None else "absent"
            )
            emit(table, flat_key, have_json, want_json)

    return StateDiff(ops=ops, conflicts=conflicts)
