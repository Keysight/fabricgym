"""SONiC desired-state IO: scoped discovery over one cfggen fetch, plus
config snapshot + counters-presence probes. Merge planning and replace
rendering live here too; driver.py's driver class delegates."""

from __future__ import annotations

import json
import logging
import shlex
from typing import TYPE_CHECKING, Any

from fabricgym.fabric import (
    DesiredInterface,
    DesiredSvi,
    DesiredVlanMember,
    LiveBundle,
    LiveNodeState,
    LiveRouterInterface,
    MergeCommandPlan,
    MergeOp,
    NodeDesiredState,
    StateDiff,
    port_number,
    resolve_bundles,
    sort_ports,
)
from fabricgym.sonic import counter_poll as sonic_counter_poll
from fabricgym.sonic import qos as sonic_qos

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from fabricgym.fabric import ManagedSSHExecutor


def discover_desired_scope(
    fetch_data: dict[str, Any],
    desired: NodeDesiredState,
    counter_poll_in_effect: dict[str, dict[str, str]] | None = None,
) -> LiveNodeState:
    """Project the full config_db dict down to the ownership set.

    `counter_poll_in_effect` is what FLEX_COUNTER_DB ran each counter-poll
    entry with ({entry: {field: value}}, `counter_poll.parse_in_effect`); an
    entry it names reads with `<field>@in_effect` for each owned field
    CONFIG_DB lacks and FLEX_COUNTER_DB held, so the diff journals it for
    cleanup. A group it does not name reads as CONFIG_DB alone."""
    port_table = fetch_data.get("PORT", {})
    interface_table = fetch_data.get("INTERFACE", {})
    vlan_table = fetch_data.get("VLAN", {})
    member_table = fetch_data.get("VLAN_MEMBER", {})
    svi_table = fetch_data.get("VLAN_INTERFACE", {})

    # The whole config_db arrives in one fetch and is filtered here: only the
    # fields named in `_discover_bundles` are read, and only for bundles
    # holding our ports (every other bundle contributes its key name).
    port_bundles, bundles, bundle_names = _discover_bundles(fetch_data, desired)
    bundle_ports = {m for b in desired.bundles for m in b.members}
    port_vlans: dict[str, list[DesiredVlanMember]] = {
        port: _port_vlan_members(member_table, port) for port in sorted(bundle_ports)
    }
    port_vlans = {p: v for p, v in port_vlans.items() if v}
    # Look for the bundle's VLAN membership under the name it will end up
    # with, so another bundle sitting on our default name is never read.
    resolved = resolve_bundles(
        desired,
        LiveNodeState(port_bundles=port_bundles, bundles=bundles, bundle_names=bundle_names),
    )

    interfaces: dict[str, DesiredInterface] = {}
    for want in desired.interfaces:
        port = port_table.get(want.name)
        if port is None:
            continue
        ip, prefix = _interface_ip(interface_table, want.name)
        interfaces[want.name] = DesiredInterface(
            name=want.name,
            mtu=int(port["mtu"]) if "mtu" in port else None,
            admin_up=port.get("admin_status", "up") == "up",
            ip=ip,
            prefix_len=prefix,
        )

    desired_vids = (
        set(desired.vlans) | {m.vlan for m in desired.vlan_members} | {s.vlan for s in desired.svis}
    )
    vlans = sorted(v for v in desired_vids if f"Vlan{v}" in vlan_table)

    desired_pairs = {(m.vlan, m.port) for m in resolved.vlan_members}
    members: list[DesiredVlanMember] = []
    for key, fields in member_table.items():
        vlan_name, _, port = key.partition("|")
        if not vlan_name.startswith("Vlan") or not port:
            continue
        vid = int(vlan_name.removeprefix("Vlan"))
        if (vid, port) in desired_pairs:
            members.append(
                DesiredVlanMember(
                    vlan=vid, port=port, tagged=fields.get("tagging_mode") == "tagged"
                )
            )

    svis: list[DesiredSvi] = []
    desired_svi_vids = {s.vlan for s in desired.svis}
    for key in svi_table:
        if "|" not in key:
            continue
        vlan_name, _, cidr = key.partition("|")
        if ":" in cidr or not vlan_name.startswith("Vlan"):
            continue
        vid = int(vlan_name.removeprefix("Vlan"))
        if vid not in desired_svi_vids:
            continue
        ip_part, _, prefix_str = cidr.partition("/")
        if prefix_str:
            svis.append(DesiredSvi(vlan=vid, ip=ip_part, prefix_len=int(prefix_str)))

    qos_live: dict[str, dict[str, Any]] = {}
    if desired.qos is not None:
        overlay = sonic_qos.flatten_overlay(sonic_qos.overlay_for(desired.qos))
        for flat_key in overlay:
            table, _, entry_key = flat_key.partition("|")
            fields = fetch_data.get(table, {}).get(entry_key)
            if fields is not None:
                qos_live[flat_key] = fields

    # Counter polling: only the fields deploy writes, so a field it never
    # touches (FLEX_COUNTER_DELAY_STATUS, ...) cannot read as a change. An
    # entry holding neither field reads as present and empty, not absent.
    # With what was in effect read, a lacking field reads as that value.
    counter_poll_live: dict[str, dict[str, Any]] = {}
    in_effect = counter_poll_in_effect or {}
    if desired.counter_poll is not None:
        for flat_key in sonic_counter_poll.overlay_for(desired.counter_poll):
            table, _, entry_key = flat_key.partition("|")
            fields = fetch_data.get(table, {}).get(entry_key)
            if in_effect.get(entry_key):
                counter_poll_live[flat_key] = sonic_counter_poll.with_in_effect(
                    fields, in_effect[entry_key]
                )
            elif fields is not None:
                counter_poll_live[flat_key] = sonic_counter_poll.owned_fields(fields)

    # Router-interface entries on our VLAN member and bundle member ports
    # only (SONiC refuses either with any INTERFACE key); other ports are
    # never read.
    router_interfaces: dict[str, LiveRouterInterface] = {}
    # A bundle's own interface is recorded on its LiveBundle instead.
    own_bundle_names = {b.name for b in desired.bundles}
    l2_ports = [m.port for m in desired.vlan_members if m.port not in own_bundle_names]
    l2_ports += [p for b in desired.bundles for p in b.members]
    for port in dict.fromkeys(l2_ports):
        cidrs = [k.partition("|")[2] for k in interface_table if k.startswith(f"{port}|")]
        if port in interface_table or cidrs:
            router_interfaces[port] = LiveRouterInterface(
                fields={k: str(v) for k, v in (interface_table.get(port) or {}).items()},
                cidrs=cidrs,
            )

    return LiveNodeState(
        interfaces=interfaces,
        vlans=vlans,
        vlan_members=members,
        svis=svis,
        qos_live=qos_live,
        overlays_live={"counter_poll": counter_poll_live} if counter_poll_live else {},
        router_interfaces=router_interfaces,
        port_bundles=port_bundles,
        bundles=bundles,
        bundle_names=bundle_names,
        port_vlans=port_vlans,
    )


def _discover_bundles(
    fetch_data: dict[str, Any], desired: NodeDesiredState
) -> tuple[dict[str, str], dict[str, LiveBundle], list[str]]:
    """(our member port -> its bundle, bundles holding our ports, every bundle name)."""
    bundle_names = sorted(fetch_data.get("PORTCHANNEL", {}), key=_name_sort_key)
    if not desired.bundles:
        return {}, {}, bundle_names
    ours = {m for b in desired.bundles for m in b.members}
    member_table = fetch_data.get("PORTCHANNEL_MEMBER", {})
    port_bundles: dict[str, str] = {}
    for key in member_table:
        bundle_name, _, port = key.partition("|")
        if port in ours:
            port_bundles[port] = bundle_name
    interface_table = fetch_data.get("PORTCHANNEL_INTERFACE", {})
    bundles: dict[str, LiveBundle] = {}
    for name in dict.fromkeys(port_bundles.values()):
        members = [k.partition("|")[2] for k in member_table if k.startswith(f"{name}|")]
        cidrs = [k.partition("|")[2] for k in interface_table if k.startswith(f"{name}|")]
        interface = (
            LiveRouterInterface(
                fields={k: str(v) for k, v in (interface_table.get(name) or {}).items()},
                cidrs=cidrs,
            )
            if name in interface_table or cidrs
            else None
        )
        bundles[name] = LiveBundle(
            fields={
                k: str(v) for k, v in (fetch_data.get("PORTCHANNEL", {}).get(name) or {}).items()
            },
            members=sort_ports(members),
            interface=interface,
        )
    return port_bundles, bundles, bundle_names


def _name_sort_key(name: str) -> tuple[int, str]:
    return (port_number(name), name)


def _port_vlan_members(member_table: dict, port: str) -> list[DesiredVlanMember]:
    """Every VLAN membership of `port`, any VLAN."""
    found: list[DesiredVlanMember] = []
    for key, fields in member_table.items():
        vlan_name, _, member = key.partition("|")
        if member == port and vlan_name.startswith("Vlan"):
            found.append(
                DesiredVlanMember(
                    vlan=int(vlan_name.removeprefix("Vlan")),
                    port=port,
                    tagged=fields.get("tagging_mode") == "tagged",
                )
            )
    return sorted(found, key=lambda m: m.vlan)


def _interface_ip(interface_table: dict, name: str) -> tuple[str | None, int | None]:
    prefix = f"{name}|"
    for key in interface_table:
        if isinstance(key, str) and key.startswith(prefix):
            cidr = key.partition("|")[2]
            if ":" in cidr:
                continue
            ip_part, _, prefix_str = cidr.partition("/")
            if prefix_str:
                return ip_part, int(prefix_str)
    return None, None


def counters_present(executor: ManagedSSHExecutor, ports: list[str]) -> bool:
    """True when COUNTERS_DB has the port->OID map entry for every port.

    Presence, NOT advancement — counters do not tick without traffic
    (docs/site/contributing/design/desired-state-deploy.md#readiness-gate). Presence proves syncd/flex-counters recovered after reload."""
    result = executor.execute_single("sonic-db-cli COUNTERS_DB HGETALL COUNTERS_PORT_NAME_MAP")
    raw = str(result.stdout).strip()
    try:
        mapping = json.loads(raw)
    except json.JSONDecodeError:
        # sonic-db-cli prints a python-dict repr on some builds
        import ast

        try:
            mapping = ast.literal_eval(raw)
        except (ValueError, SyntaxError):
            return False
    if not isinstance(mapping, dict):
        return False
    return all(p in mapping for p in ports)


def bundle_problems(executor: ManagedSSHExecutor, bundles: dict[str, list[str]]) -> list[str]:
    """One line per bundle whose LACP is not up: APPL_DB `LAG_TABLE:<name>`
    `oper_status` must be `up` and every member's `LAG_MEMBER_TABLE:<name>:<port>`
    `status` must be `enabled` (APPL_DB keys use `:` separators).

    Every read goes in one command, one `echo` line per read so an absent
    key still prints its (empty) line and the output parses by position."""
    reads = [(name, None) for name in bundles] + [
        (name, port) for name, members in bundles.items() for port in members
    ]
    script = "; ".join(
        f"echo \"$(sonic-db-cli APPL_DB HGET '{_lag_key(name, port)}' "
        f'{"oper_status" if port is None else "status"})"'
        for name, port in reads
    )
    lines = str(executor.execute_single(script).stdout).splitlines()
    values = {read: (lines[i].strip() if i < len(lines) else "") for i, read in enumerate(reads)}
    problems: list[str] = []
    for name, members in bundles.items():
        status = values[(name, None)]
        unselected = [
            f"{port} ({values[(name, port)] or 'absent'})"
            for port in members
            if values[(name, port)] != "enabled"
        ]
        if status != "up" or unselected:
            problems.append(
                f"{name} oper_status={status or 'absent'}; members not selected: "
                + (", ".join(unselected) or "none")
            )
    return problems


def _lag_key(name: str, port: str | None) -> str:
    return f"LAG_TABLE:{name}" if port is None else f"LAG_MEMBER_TABLE:{name}:{port}"


# Apply slots (design doc, "SONiC apply order"). A table can hold more than
# one slot: a `vlan_member` delete (a bundle member port leaving its VLANs)
# runs before any bundle op, a create after the members join; MTU/admin on a
# port joining a bundle runs before it joins (SONiC refuses a member whose
# MTU differs, and refuses `config interface mtu` once it is in). Plans
# without bundle ops keep the order they always had.
_APPLY_SLOTS = [
    "vlan",
    "router_interface",  # cleared before its port can become a VLAN or bundle member
    "vlan_member_delete",
    "bundle_interface",
    "bundle_member_delete",
    "bundle",
    "joining_port",
    "bundle_member",
    "vlan_member",
    "interface_mtu",
    "interface_admin",
    "interface_ip",
    "svi",
    "qos",
    "counter_poll",
]


def _apply_slot(op: MergeOp, joining: set[str]) -> int:
    if op.table in ("interface_mtu", "interface_admin") and op.key in joining:
        slot = "joining_port"
    elif op.table in ("vlan_member", "bundle_member") and op.kind == "delete":
        slot = f"{op.table}_delete"
    else:
        slot = op.table
    return _APPLY_SLOTS.index(slot)


def _in_apply_order(ops: list[MergeOp]) -> list[MergeOp]:
    """`ops` sorted (stably) into apply slots. A port is joining when the
    same ops add it to a bundle."""
    joining = {
        op.key.partition("|")[2]
        for op in ops
        if op.table == "bundle_member" and op.kind == "create"
    }
    return sorted(ops, key=lambda op: _apply_slot(op, joining))


def plan_merge_commands(diff: StateDiff, desired: NodeDesiredState) -> MergeCommandPlan:
    """Translate a StateDiff into ordered SONiC CLI commands plus a QoS overlay.

    QoS ops go through `sonic-cfggen --write-to-db` (native `config` CLI has
    no per-key QoS verb), so they're collected into the plan's `native` overlay instead of
    `commands`. BUFFER_QUEUE ranges must be DELeted before a split range is
    written or SAI rejects the overlap (sonic_qos gotcha #2).
    """
    commands: list[str] = []
    pre: list[str] = []
    overlay: dict[str, dict[str, Any]] = {}
    ordered = _in_apply_order(diff.ops)
    for op in ordered:
        if op.table == "vlan":
            commands.append(f"sudo config vlan add {op.key}")
        elif op.table == "router_interface":
            commands.extend(_l3_interface_remove("INTERFACE", op))
        elif op.table == "bundle_interface":
            commands.extend(_l3_interface_remove("PORTCHANNEL_INTERFACE", op))
        elif op.table == "vlan_member":
            vid, _, port = op.key.partition("|")
            if op.kind in ("modify", "delete"):
                commands.append(f"sudo config vlan member del {vid} {port}")
            if op.kind != "delete":
                flag = "-u " if op.after == "untagged" else ""
                commands.append(f"sudo config vlan member add {flag}{vid} {port}")
        elif op.table == "bundle_member":
            bundle, _, port = op.key.partition("|")
            verb = "del" if op.kind == "delete" else "add"
            commands.append(f"sudo config portchannel member {verb} {bundle} {port}")
        elif op.table == "bundle":
            if op.kind == "create":
                # Fields set explicitly from the op, whatever defaults this
                # SONiC version's `portchannel add` gives a new bundle.
                fields = json.loads(op.after)
                commands.append(f"sudo config portchannel add {op.key}")
                for field in ("mtu", "admin_status"):
                    if field in fields:
                        commands.append(_bundle_field_command(op.key, field, fields[field]))
            else:
                name, _, field = op.key.partition("|")
                commands.append(_bundle_field_command(name, field, op.after))
        elif op.table == "interface_mtu":
            commands.append(f"sudo config interface mtu {op.key} {op.after}")
        elif op.table == "interface_admin":
            commands.append(_admin_command(op.key, op.after))
        elif op.table == "interface_ip":
            if op.kind == "modify" and op.before:
                commands.append(f"sudo config interface ip remove {op.key} {op.before} || true")
            commands.append(f"sudo config interface ip add {op.key} {op.after}")
        elif op.table == "svi":
            if op.kind == "modify" and op.before:
                commands.append(f"sudo config interface ip remove {op.key} {op.before} || true")
            commands.append(f"sudo config interface ip add {op.key} {op.after}")
        elif op.table == "qos":
            table, _, entry_key = op.key.partition("|")
            overlay.setdefault(table, {})[entry_key] = json.loads(op.after)
        elif op.table == "counter_poll":
            # HSET, never DEL + write: orchagent applies only what a SET carries.
            commands.append(_hset_command(op.key, json.loads(op.after or "{}")))

    if overlay:
        buffer_ports = {key.split("|")[0] for key in overlay.get("BUFFER_QUEUE", {})}
        pre.extend(
            f"sonic-db-cli CONFIG_DB DEL '{key}'"
            for key in sonic_qos.pre_delete_keys(sorted(buffer_ports))
        )
    return MergeCommandPlan(pre_commands=pre, commands=commands, native=overlay or None, save=True)


# Data-plane tables the desired-state model owns wholesale when rendering a
# node's target config (`render_replace_config`: baseline (+) law).
# Everything NOT listed is preserved verbatim from the captured baseline
# (DEVICE_METADATA, MGMT_*, FEATURE, AAA, platform/breakout, qos maps, ...).
# Extending the model to a new table means adding it here DELIBERATELY
# (docs/site/contributing/design/desired-state-deploy.md#known-limitations).
REPLACE_TABLES = frozenset(
    {
        "VLAN",
        "VLAN_MEMBER",
        "VLAN_INTERFACE",
        "INTERFACE",
        "BUFFER_POOL",
        "BUFFER_PROFILE",
        "BUFFER_PG",
        "BUFFER_QUEUE",
        "QUEUE",
        "WRED_PROFILE",
        "SCHEDULER",
        "PORT_QOS_MAP",
    }
)


def render_replace_config(baseline: dict[str, Any], desired: NodeDesiredState) -> dict[str, Any]:
    """Render a full config_db dict -- a strict node's target (baseline (+) law).

    Preserve-by-default: everything outside `REPLACE_TABLES` is copied
    verbatim from `baseline` (DEVICE_METADATA, MGMT_*, FEATURE, ...).
    The listed tables are dropped and rebuilt wholesale from `desired`;
    PORT attrs (mtu/admin_status) are patched in place for desired
    interfaces only, leaving other ports' PORT entries untouched.
    """
    import copy

    out = {k: copy.deepcopy(v) for k, v in baseline.items() if k not in REPLACE_TABLES}

    if desired.vlans:
        out["VLAN"] = {f"Vlan{v}": {"vlanid": str(v)} for v in desired.vlans}
    if desired.vlan_members:
        out["VLAN_MEMBER"] = {
            f"Vlan{m.vlan}|{m.port}": {"tagging_mode": "tagged" if m.tagged else "untagged"}
            for m in desired.vlan_members
        }
    if desired.svis:
        svi_table: dict[str, dict] = {}
        for svi in desired.svis:
            svi_table[f"Vlan{svi.vlan}"] = {}
            svi_table[f"Vlan{svi.vlan}|{svi.ip}/{svi.prefix_len}"] = {}
        out["VLAN_INTERFACE"] = svi_table

    iface_table: dict[str, dict] = {}
    for iface in desired.interfaces:
        if iface.ip is not None and iface.prefix_len is not None:
            iface_table[iface.name] = {}
            iface_table[f"{iface.name}|{iface.ip}/{iface.prefix_len}"] = {}
    if iface_table:
        out["INTERFACE"] = iface_table

    # A bundle member's PORT mtu mirrors the diff: a port already in its
    # bundle (here: in the baseline) keeps its row, since the bundle's MTU
    # governs and SONiC never rewrites a member's PORT row; a port about to
    # join gets the bundle's MTU, as the merge plan sets it before joining.
    bundle_of = {p: b for b in desired.bundles for p in b.members}
    baseline_members = baseline.get("PORTCHANNEL_MEMBER", {})
    port_table = out.get("PORT", {})
    for iface in desired.interfaces:
        entry = port_table.get(iface.name)
        if entry is None:
            raise ValueError(
                f"desired interface {iface.name!r} not in baseline PORT table on "
                f"{desired.node}; check the port naming / breakout config"
            )
        mtu = iface.mtu
        bundle = bundle_of.get(iface.name)
        if bundle is not None:
            joined = f"{bundle.name}|{iface.name}" in baseline_members
            mtu = None if joined else bundle.mtu
        if mtu is not None:
            entry["mtu"] = str(mtu)
        entry["admin_status"] = "up" if iface.admin_up else "down"

    _render_bundles(out, desired)

    if desired.qos is not None:
        for table, entries in sonic_qos.overlay_for(desired.qos).items():
            out.setdefault(table, {}).update(copy.deepcopy(entries))
    if desired.counter_poll is not None:
        # FLEX_COUNTER_TABLE is not in REPLACE_TABLES: every group deploy
        # does not set, and every field it does not write, stays as the
        # baseline has it. Only the owned fields are patched in.
        for flat_key, fields in sonic_counter_poll.overlay_for(desired.counter_poll).items():
            table, _, entry_key = flat_key.partition("|")
            out.setdefault(table, {}).setdefault(entry_key, {}).update(fields)
    return out


# What `config portchannel add` writes into a new PORTCHANNEL entry; a new
# bundle's target starts here so strict and permissive converge to the same
# CONFIG_DB.
_PORTCHANNEL_ADD_DEFAULTS = {
    "admin_status": "up",
    "mtu": "9100",
    "lacp_key": "auto",
    "fast_rate": "false",
    "min_links": "1",
}


def _render_bundles(out: dict[str, Any], desired: NodeDesiredState) -> None:
    """Patch the bundle tables in `out` (a copy of the baseline) in place.

    Bundle tables are not in REPLACE_TABLES: only our bundles change.
    `desired` is name-resolved, so a bundle named like one already in the
    baseline is a reused bundle: its owned PORTCHANNEL fields are patched
    (the rest kept), foreign members and its router interface are dropped.
    A new bundle gets the entry `config portchannel add` would write.
    """
    if not desired.bundles:
        return
    channels = out.setdefault("PORTCHANNEL", {})
    members = out.setdefault("PORTCHANNEL_MEMBER", {})
    interfaces = out.get("PORTCHANNEL_INTERFACE", {})
    ours = {b.name for b in desired.bundles}
    our_ports = {p for b in desired.bundles for p in b.members}
    for key in [
        k for k in members if k.partition("|")[0] in ours or k.partition("|")[2] in our_ports
    ]:
        del members[key]  # foreign members of a reused bundle; our ports leaving others
    for key in [k for k in interfaces if k.partition("|")[0] in ours]:
        del interfaces[key]
    if "PORTCHANNEL_INTERFACE" in out and not interfaces:
        del out["PORTCHANNEL_INTERFACE"]
    for bundle in desired.bundles:
        entry = channels.get(bundle.name)
        if entry is None:
            entry = channels[bundle.name] = dict(_PORTCHANNEL_ADD_DEFAULTS)
        if bundle.mtu is not None:
            entry["mtu"] = str(bundle.mtu)
        entry["admin_status"] = "up" if bundle.admin_up else "down"
        for port in bundle.members:
            members[f"{bundle.name}|{port}"] = {}


def owned_configdb_keys(desired: NodeDesiredState) -> set[str]:
    """Every config_db key the desired state maps to -- the ownership set used
    by owned-scope attestation, round-trip verification (docs/site/contributing/design/desired-state-deploy.md#teardown), and
    drift-check.

    PORTCHANNEL is field-scoped the same way (``mtu``, ``admin_status``).
    PORT is ownership-scoped per field (``PORT|<name>|mtu``,
    ``PORT|<name>|admin_status``) rather than whole-entry, since a PORT row
    also carries attrs (lanes, speed, fec, ...) this model never touches.
    A bundle member's ``PORT|<name>|mtu`` is not owned: the bundle's
    ``PORTCHANNEL|<name>|mtu`` governs, and SONiC leaves member PORT rows
    alone when the bundle's MTU changes. Counter polling is field-scoped too
    (``FLEX_COUNTER_TABLE|<group>|POLL_INTERVAL`` and ``|FLEX_COUNTER_STATUS``),
    for the groups the spec sets only.
    """
    owned: set[str] = set()
    bundled = {p for b in desired.bundles for p in b.members}
    for vid in desired.vlans:
        owned.add(f"VLAN|Vlan{vid}")
    addressed = {i.name for i in desired.interfaces if i.ip is not None}
    for bundle in desired.bundles:
        # Field-scoped like PORT: a created bundle's whole entry is ours, but
        # owned keys cannot tell created from reused, and field scope is the
        # safe subset for both.
        if bundle.mtu is not None:
            owned.add(f"PORTCHANNEL|{bundle.name}|mtu")
        owned.add(f"PORTCHANNEL|{bundle.name}|admin_status")
        owned.add(f"PORTCHANNEL_INTERFACE|{bundle.name}")
        for port in bundle.members:
            owned.add(f"PORTCHANNEL_MEMBER|{bundle.name}|{port}")
            owned.add(f"INTERFACE|{port}")
    for member in desired.vlan_members:
        owned.add(f"VLAN_MEMBER|Vlan{member.vlan}|{member.port}")
        if member.port not in addressed:
            # Deploy removes a member port's router interface; owning the
            # bare key makes attestation and drift check it stays gone
            # (SONiC keeps it while any CIDR remains, so CIDR keys need not
            # be owned, and they are not derivable from the spec).
            owned.add(f"INTERFACE|{member.port}")
    for svi in desired.svis:
        owned.add(f"VLAN_INTERFACE|Vlan{svi.vlan}")
        owned.add(f"VLAN_INTERFACE|Vlan{svi.vlan}|{svi.ip}/{svi.prefix_len}")
    for iface in desired.interfaces:
        if iface.ip is not None and iface.prefix_len is not None:
            owned.add(f"INTERFACE|{iface.name}")
            owned.add(f"INTERFACE|{iface.name}|{iface.ip}/{iface.prefix_len}")
        if iface.mtu is not None and iface.name not in bundled:
            owned.add(f"PORT|{iface.name}|mtu")
        owned.add(f"PORT|{iface.name}|admin_status")
    if desired.qos is not None:
        owned.update(sonic_qos.flatten_overlay(sonic_qos.overlay_for(desired.qos)))
        for port in desired.qos.ports:
            owned.add(f"BUFFER_QUEUE|{port}|0-{sonic_qos.NUM_QUEUES - 1}")
    if desired.counter_poll is not None:
        # Field-scoped like PORT: only the fields deploy writes.
        for flat_key in sonic_counter_poll.overlay_for(desired.counter_poll):
            owned.update(f"{flat_key}|{f}" for f in sonic_counter_poll.OWNED_FIELDS)
    return owned


def _router_interface_before(before: str | None) -> tuple[dict[str, str], list[str]]:
    """The fields and CIDRs a ``router_interface`` or ``portchannel_interface``
    delete op journaled."""
    recorded = json.loads(before or "{}")
    return dict(recorded.get("fields", {})), list(recorded.get("cidrs", []))


def _l3_interface_remove(table: str, op: MergeOp) -> list[str]:
    """Remove every CIDR, then the bare entry (no CLI verb removes that)."""
    commands = [
        f"sudo config interface ip remove {op.key} {cidr}"
        for cidr in _router_interface_before(op.before)[1]
    ]
    commands.append(f"sonic-db-cli CONFIG_DB DEL '{table}|{op.key}'")
    return commands


def _l3_interface_restore(table: str, op: MergeOp) -> list[str]:
    """Recreate the entry with its fields (``NULL NULL`` is SONiC's spelling
    of an empty hash), then its CIDRs. `|| true`: after a failed deploy the
    removal may never have happened, and the round-trip check reports what
    did not come back."""
    fields, cidrs = _router_interface_before(op.before)
    pairs = (
        " ".join(f"{shlex.quote(k)} {shlex.quote(v)}" for k, v in sorted(fields.items()))
        or "NULL NULL"
    )
    return [
        f"sonic-db-cli CONFIG_DB HSET '{table}|{op.key}' {pairs}",
        *(f"sudo config interface ip add {op.key} {cidr} || true" for cidr in cidrs),
    ]


_VLAN_MEMBER_STATE = "VLAN_MEMBER_TABLE"


def _unless_exists(key: str, command: str) -> str:
    """Run `command` only when CONFIG_DB lacks `key`.

    Makes a restore idempotent without hiding a refusal: when the deploy
    never removed the key (a failed deploy journals every op of its plan), the
    restore is skipped; otherwise a SONiC refusal fails the line, which
    stops the teardown batch loudly. Used for keys outside the round-trip
    check's owned set, where `|| true` would lose the failure."""
    return f"sonic-db-cli CONFIG_DB EXISTS '{key}' | grep -qx 1 || {command}"


def _if_exists(key: str, command: str) -> str:
    """Run `command` only when CONFIG_DB holds `key`: the undo of something
    deploy may never have created (a failed push journals every op of its
    plan, since the executor cannot say how far the batch got)."""
    return f"sonic-db-cli CONFIG_DB EXISTS '{key}' | grep -qx 0 || {command}"


def vlan_delete_command(vid: str, *, interval_s: int = 1, timeout_s: int = 45) -> str:
    """Delete VLAN `vid` once SONiC has drained it, one shell line.

    `config vlan del` returns before vlanmgrd has taken the members out of
    the kernel bridge and before learned MACs age out. orchagent then gets
    the VLAN delete while the VLAN is non-empty, retries it, and can crash
    (a second queued remove runs with a null oid), restarting the whole
    switch. So wait until STATE_DB holds no `VLAN_MEMBER_TABLE|Vlan<vid>|*`
    and no `FDB_TABLE|Vlan<vid>:*` keys. On timeout the line fails, naming
    what is left, and never issues the delete; the teardown batch stops
    there. Skipped entirely when CONFIG_DB has no such VLAN. The timeout
    stays under the SSH executor's 60 s per-command limit, so a VLAN that
    never drains reports its own message instead of a bare SSH timeout."""
    vlan = f"Vlan{vid}"
    poll = (
        f"left=$(sonic-db-cli STATE_DB KEYS '{_VLAN_MEMBER_STATE}|{vlan}|*'; "
        f"sonic-db-cli STATE_DB KEYS 'FDB_TABLE|{vlan}:*')"
    )
    drain = (
        f'( n=0; while {poll}; [ -n "$left" ] && [ $n -lt {timeout_s} ]; '
        f"do n=$((n+{interval_s})); sleep {interval_s}; done; "
        f'[ -z "$left" ] || {{ echo "{vlan} did not drain in {timeout_s}s; still in STATE_DB: '
        f"$(echo $left | tr '\\n' ' ')\" >&2; false; }} )"
    )
    return _if_exists(f"VLAN|{vlan}", f"{{ {drain} && sudo config vlan del {vid}; }}")


def vlan_fdb_flush_command(vid: str, *, interval_s: int = 1, timeout_s: int = 15) -> str:
    """Flush VLAN `vid`'s learned MACs while its ports are still members, one
    shell line; teardown emits it before the VLAN's first member removal.

    On SONiC 202411, when ports leave a VLAN while MACs are learned on them,
    orchagent's FDB record (STATE_DB `FDB_TABLE`, written by FdbOrch) can
    keep those MACs, and `config vlan del` is then refused forever ("still
    has N FDB entries"). A flush after the members have left does nothing,
    because the entries' bridge ports are gone; a flush while they are still
    members empties the record in about a second. So: `fdbclear -v Vlan<vid>`
    (orchagent resolves the target with `getPort`, so it must be the alias;
    a bare number is silently ignored, and fdbclear without `-v` would flush
    the whole, possibly shared, switch), then wait until STATE_DB holds no
    `FDB_TABLE|Vlan<vid>:*`. A host may relearn a MAC between the flush and
    the member removal; the member removal's own per-port flush normally
    clears those, and the drain wait before `config vlan del` still catches
    any that stay.

    On timeout the line fails, naming the leftover keys (the flush did not
    take), and the teardown batch stops before any member is removed. A
    failed fdbclear fails the line too. Skipped entirely when CONFIG_DB has
    no such VLAN."""
    vlan = f"Vlan{vid}"
    wait = (
        f"( n=0; while left=$(sonic-db-cli STATE_DB KEYS 'FDB_TABLE|{vlan}:*'); "
        f'[ -n "$left" ] && [ $n -lt {timeout_s} ]; '
        f"do n=$((n+{interval_s})); sleep {interval_s}; done; "
        f'[ -z "$left" ] || {{ echo "{vlan} FDB still in STATE_DB {timeout_s}s after '
        f"fdbclear -v {vlan}: $(echo $left | tr '\\n' ' ')\" >&2; false; }} )"
    )
    flush = (
        f"sudo fdbclear -v {vlan} >/dev/null "
        f'|| {{ echo "{vlan}: fdbclear -v {vlan} failed" >&2; false; }}'
    )
    return _if_exists(f"VLAN|{vlan}", f"{{ {{ {flush}; }} && {wait}; }}")


def _unless_field(key: str, field: str, value: str, command: str) -> str:
    """Run `command` only when CONFIG_DB's `key` `field` is not already
    `value`: a restore that deploy may never have overwritten. Needed where
    the restore itself can be refused, as `config interface mtu` is on a
    port still in a bundle the failed deploy never took it out of."""
    return f"sonic-db-cli CONFIG_DB HGET '{key}' {field} | grep -qx {value} || {command}"


def _admin_command(name: str, status: str) -> str:
    verb = "startup" if status == "up" else "shutdown"
    return f"sudo config interface {verb} {name}"


def _bundle_field_command(name: str, field: str, value: str) -> str:
    """Set one owned PORTCHANNEL field (`mtu` or `admin_status`)."""
    if field == "mtu":
        # `config interface mtu` goes through portconfig, which refuses a
        # LAG; teammgrd applies a PORTCHANNEL mtu change.
        return f"sonic-db-cli CONFIG_DB HSET 'PORTCHANNEL|{name}' mtu {value}"
    if field == "admin_status":
        return _admin_command(name, value)
    raise ValueError(f"portchannel field {field!r} on {name} is not one core sets")


def _hset_command(key: str, fields: dict[str, Any]) -> str:
    pairs = " ".join(f"{shlex.quote(k)} {shlex.quote(str(v))}" for k, v in sorted(fields.items()))
    return f"sonic-db-cli CONFIG_DB HSET '{key}' {pairs}"


def _counter_poll_restore(op: MergeOp, baseline: dict[str, Any]) -> list[str]:
    """Put one FLEX_COUNTER_TABLE entry back as it was before deploy, at runtime too.

    A modify journaled the entry's owned fields in `before`, with
    `<field>@in_effect` for each one it lacked (absent entry: all of them).
    Orchagent ignores an HDEL or DEL (`counter_poll` module docstring), so a
    lacking field is first written back as the value that was in effect,
    then removed: the running group returns to its prior value and CONFIG_DB
    to the baseline (an entry that was absent goes once its last field does).
    A create means the live read found no entry and read nothing in effect;
    the baseline snapshot backs up its journal (an entry it holds is
    restored, not deleted). Idempotent, so a failed deploy's journal
    restores cleanly too.

    A field deploy added with no observed in-effect value (FLEX_COUNTER_DB
    lacked the group or the field, or the journal predates the read) is
    only removed, never written from a guess: polling stays as deploy set
    it, and a warning names the group."""
    in_effect: dict[str, str] = {}
    if op.kind == "modify" and op.before is not None:
        before: dict[str, Any] | None
        before, in_effect = sonic_counter_poll.split_in_effect(json.loads(op.before))
    else:
        table, _, entry_key = op.key.partition("|")
        entry = baseline.get(table, {}).get(entry_key)
        before = sonic_counter_poll.owned_fields(entry) if entry is not None else None
    added = sorted(set(json.loads(op.after or "{}")) - set(before or {}))
    unseen = [f for f in added if f not in in_effect]
    if unseen:
        entry = op.key.partition("|")[2]
        group = sonic_counter_poll.FLEX_GROUPS.get(entry, entry)
        logger.warning(
            "counter-poll cleanup: no running %s read for FLEX_COUNTER_DB group %s before "
            "deploy; removing it from CONFIG_DB leaves polling as deploy set it",
            "/".join(unseen),
            group,
        )
    if before is None:
        return [f"sonic-db-cli CONFIG_DB DEL '{op.key}'"]
    restore = {**before, **{f: in_effect[f] for f in added if f in in_effect}}
    commands = [_hset_command(op.key, restore)] if restore else []
    if added:
        commands.append(f"sonic-db-cli CONFIG_DB HDEL '{op.key}' {' '.join(added)}")
    return commands


def generate_teardown_commands(
    applied_ops: list[MergeOp], baseline: dict[str, Any]
) -> MergeCommandPlan:
    """Undo `applied_ops` in reverse *applied* order, restoring `before` on
    modifies and deletes.

    The journal is in diff order, not apply order (interface ops come first
    in the diff but a joining port's MTU/admin is applied just before it
    joins), so the journal is put into apply slots first and then reversed:
    bundle VLAN membership off, our members out, joining ports' MTU/admin
    restored (only possible once out of the bundle, and needed before a
    moved port rejoins its old bundle), created bundle deleted (or reused
    bundle's fields restored), foreign and moved members back, the bundle's
    IPs, then member ports' VLAN memberships and router interfaces.

    Each VLAN's learned MACs are flushed (`vlan_fdb_flush_command`) just
    before its first member removal, and `config vlan del` waits for the
    VLAN to drain (`vlan_delete_command`).

    Counter-poll entries get the journaled fields written back (HSET), with
    the value that was in effect for each field deploy added, and then each
    added field HDELed: orchagent ignores the removal, so the write is what
    puts the running group back (`_counter_poll_restore`).

    QoS creates are DELeted from CONFIG_DB and any baseline value for that
    key -- including the original full-range BUFFER_QUEUE key that a split
    overlay replaced -- is re-added via a restore overlay.
    """
    commands: list[str] = []
    pre: list[str] = []
    restore_overlay: dict[str, dict[str, Any]] = {}
    flushed: set[str] = set()

    def member_del(vid: str, port: str) -> None:
        # Flush the VLAN's MACs once, before its first member leaves (see
        # vlan_fdb_flush_command): also for a VLAN teardown does not delete.
        if vid not in flushed:
            flushed.add(vid)
            commands.append(vlan_fdb_flush_command(vid))
        commands.append(
            _if_exists(f"VLAN_MEMBER|Vlan{vid}|{port}", f"sudo config vlan member del {vid} {port}")
        )

    for op in reversed(_in_apply_order(applied_ops)):
        if op.table == "counter_poll":
            commands.extend(_counter_poll_restore(op, baseline))
        elif op.table == "qos":
            table, _, entry_key = op.key.partition("|")
            pre.append(f"sonic-db-cli CONFIG_DB DEL '{op.key}'")
            baseline_val = baseline.get(table, {}).get(entry_key)
            if baseline_val is not None:
                restore_overlay.setdefault(table, {})[entry_key] = baseline_val
            if table == "BUFFER_QUEUE":
                port = entry_key.split("|")[0]
                full_key = f"{port}|0-{sonic_qos.NUM_QUEUES - 1}"
                full_val = baseline.get("BUFFER_QUEUE", {}).get(full_key)
                if full_val is not None:
                    restore_overlay.setdefault("BUFFER_QUEUE", {})[full_key] = full_val
        elif op.kind == "delete":
            # Restores of what deploy removed. After a failed deploy (whose
            # journal holds every op of the plan) the removal may never have
            # happened, so each restore is idempotent.
            if op.table == "router_interface":
                commands.extend(_l3_interface_restore("INTERFACE", op))
            elif op.table == "bundle_interface":
                commands.extend(_l3_interface_restore("PORTCHANNEL_INTERFACE", op))
            elif op.table == "bundle_member":
                # Back into the bundle it was taken from (a foreign member, or
                # our port moved out of another bundle).
                port = op.key.partition("|")[2]
                commands.append(
                    _unless_exists(
                        f"PORTCHANNEL_MEMBER|{op.before}|{port}",
                        f"sudo config portchannel member add {op.before} {port}",
                    )
                )
            elif op.table == "vlan_member":
                vid, _, port = op.key.partition("|")
                flag = "-u " if op.before == "untagged" else ""
                commands.append(
                    _unless_exists(
                        f"VLAN_MEMBER|Vlan{vid}|{port}",
                        f"sudo config vlan member add {flag}{vid} {port}",
                    )
                )
        elif op.kind == "modify":
            # Restores are idempotent: after a failed deploy the overwrite
            # may never have happened.
            if op.table == "interface_mtu" and op.before:
                commands.append(
                    _unless_field(
                        f"PORT|{op.key}",
                        "mtu",
                        op.before,
                        f"sudo config interface mtu {op.key} {op.before}",
                    )
                )
            elif op.table == "interface_admin" and op.before:
                commands.append(_admin_command(op.key, op.before))
            elif op.table == "bundle":
                name, _, field = op.key.partition("|")
                if op.before == "absent":
                    # The field was missing live: remove it, never write
                    # the diff's sentinel back. CONFIG_DB only, like the
                    # PORT HDELs below: no `config` verb clears the field.
                    commands.append(f"sonic-db-cli CONFIG_DB HDEL 'PORTCHANNEL|{name}' {field}")
                elif op.before:
                    commands.append(_bundle_field_command(name, field, op.before))
            elif op.table in ("interface_ip", "svi") and op.before:
                table = "INTERFACE" if op.table == "interface_ip" else "VLAN_INTERFACE"
                commands.append(f"sudo config interface ip remove {op.key} {op.after} || true")
                commands.append(
                    _unless_exists(
                        f"{table}|{op.key}|{op.before}",
                        f"sudo config interface ip add {op.key} {op.before}",
                    )
                )
            elif op.table == "vlan_member":
                vid, _, port = op.key.partition("|")
                member_del(vid, port)
                flag = "-u " if op.before == "untagged" else ""
                commands.append(f"sudo config vlan member add {flag}{vid} {port}")
        else:  # created by us -> delete, unless it never got created
            if op.table in ("interface_ip", "svi"):
                commands.append(f"sudo config interface ip remove {op.key} {op.after} || true")
            elif op.table == "vlan_member":
                vid, _, port = op.key.partition("|")
                member_del(vid, port)
            elif op.table == "bundle_member":
                bundle, _, port = op.key.partition("|")
                commands.append(
                    _if_exists(
                        f"PORTCHANNEL_MEMBER|{bundle}|{port}",
                        f"sudo config portchannel member del {bundle} {port}",
                    )
                )
            elif op.table == "bundle":
                # Reverse order has already taken its members and VLAN
                # memberships off (SONiC refuses to delete it otherwise).
                commands.append(
                    _if_exists(f"PORTCHANNEL|{op.key}", f"sudo config portchannel del {op.key}")
                )
            elif op.table == "vlan":
                commands.append(vlan_delete_command(op.key))
            elif op.table == "interface_mtu":
                # no "config interface mtu" verb clears the key; the field was
                # absent pre-deploy, so drop it from CONFIG_DB directly.
                commands.append(f"sonic-db-cli CONFIG_DB HDEL 'PORT|{op.key}' mtu")
            elif op.table == "interface_admin":
                commands.append(f"sonic-db-cli CONFIG_DB HDEL 'PORT|{op.key}' admin_status")
    return MergeCommandPlan(
        pre_commands=pre, commands=commands, native=restore_overlay or None, save=True
    )
