"""``fakenos``: a NOS that exists only in memory.

Each device is a flat ``{table: {key: value}}`` store using the state diff's
own tables and keys (`MergeOp`), so applying a plan is setting or removing
entries, and a snapshot is a copy of the store. The driver records every call
in the lab (`FakeLab.calls`) as ``(method, node)``; ``node`` is empty for the
calls that are not told which node they serve (pure planning methods).
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from typing import Any

from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.credentials import Credential
from fabricgym._domain.fabric.desired import (
    DesiredInterface,
    DesiredSvi,
    DesiredVlanMember,
    LiveBundle,
    LiveNodeState,
    LiveRouterInterface,
    MergeOp,
    NodeDesiredState,
    StateDiff,
)
from fabricgym._infrastructure.fabric.attestation import AttestationResult
from fabricgym._infrastructure.fabric.nos_adapter import (
    BgpIdentity,
    MergeCommandPlan,
    PeerInfo,
)
from fabricgym._infrastructure.fabric.nos_registry import DriverCapabilities, NosDefinition
from fabricgym._infrastructure.fabric.state_diff import compute_state_diff
from fabricgym._infrastructure.fabric.switch_reads import SwitchReadsDefault

Tables = dict[str, dict[str, str]]


def _label(host: str) -> str:
    return host.split(".")[0].lower()


@dataclass
class FakeDevice:
    """One switch: its hostname, config store and LLDP neighbors."""

    hostname: str
    tables: Tables = field(default_factory=dict)
    neighbors: dict[str, PeerInfo] = field(default_factory=dict)
    drop_on_apply: set[tuple[str, str]] = field(default_factory=set)
    """``(table, key)`` entries an `apply_plan` silently fails to write."""
    batches: list[list[str]] = field(default_factory=list)

    def snapshot(self) -> Tables:
        return {t: dict(entries) for t, entries in sorted(self.tables.items()) if entries}


@dataclass
class FakeLab:
    """Every fake device, by hostname, and the calls the driver received."""

    devices: dict[str, FakeDevice] = field(default_factory=dict)
    calls: list[tuple[str, str]] = field(default_factory=list)

    def wire(self, bound: BoundTopology) -> None:
        """A device per node, cabled as the bound's links say."""
        self.devices = {}
        self.calls = []
        host_of = {n.name: _label(n.host or n.name) for n in bound.nodes}
        for name in host_of.values():
            self.devices[name] = FakeDevice(hostname=name)
        for link in bound.links:
            for local, port, peer, peer_port in (
                (link.src_node, link.src_port, link.dst_node, link.dst_port),
                (link.dst_node, link.dst_port, link.src_node, link.src_port),
            ):
                self.devices[host_of[local]].neighbors[port] = PeerInfo(
                    sysname=host_of[peer], port_id=peer_port, port_id_subtype="ifname"
                )

    def device(self, name: str) -> FakeDevice:
        return self.devices[name]


LAB = FakeLab()


class FakeSession:
    """An in-memory session to one device; `execute_batch` records the batch."""

    def __init__(self, host: str) -> None:
        self.host = host
        self.device = LAB.device(_label(host))

    def execute_batch(self, commands: list[str]) -> None:
        self.device.batches.append(list(commands))

    def close(self) -> None:
        pass


def _session(executor: Any) -> FakeSession:
    assert isinstance(executor, FakeSession), executor
    return executor


def _apply(tables: Tables, op: MergeOp, *, undo: bool = False) -> None:
    """Write one op (or its inverse) to the store."""
    if op.table == "bundle" and "|" in op.key:  # a field of an existing bundle
        name, fld = op.key.split("|", 1)
        fields = json.loads(tables["bundle"][name])
        value = op.before if undo else op.after
        if value in (None, "absent"):
            fields.pop(fld, None)
        else:
            fields[fld] = value
        tables["bundle"][name] = json.dumps(fields)
        return
    if undo:
        if op.kind == "create":
            value = "absent"
        elif op.table == "bundle_member":
            value = "present"  # `before` names the bundle the port left
        else:
            value = op.before or "absent"
    else:
        value = op.after
    entries = tables.setdefault(op.table, {})
    if value == "absent":
        entries.pop(op.key, None)
    else:
        entries[op.key] = value


def _split_cidr(cidr: str | None) -> tuple[str | None, int | None]:
    if cidr is None:
        return None, None
    ip, _, prefix = cidr.partition("/")
    return ip, int(prefix)


class FakeNosDriver(SwitchReadsDefault):
    """The fakenos driver: every method core calls on deploy, drift and destroy."""

    capabilities = DriverCapabilities(desired_state=True, bundles=True, strict=True)

    @staticmethod
    def _record(method: str, node: str = "") -> None:
        LAB.calls.append((method, node))

    # -- sessions and discovery -------------------------------------------

    def open_session(self, *, host: str, credential: Credential, vrf: str | None) -> FakeSession:
        self._record("open_session", _label(host))
        return FakeSession(host)

    def discover_hostname(self, session: Any) -> str:
        s = _session(session)
        self._record("discover_hostname", s.device.hostname)
        return s.device.hostname

    def detect_version(self, executor: Any) -> str:
        self._record("detect_version", _session(executor).device.hostname)
        return "1"

    def validate_version(self, detected: str, expected: str) -> list[str]:
        return []

    def discover_interfaces(self, executor: Any) -> list[dict[str, Any]]:
        s = _session(executor)
        self._record("discover_interfaces", s.device.hostname)
        ports = sorted(s.device.neighbors) or ["eth1"]
        return [{"name": p, "admin_state": "up", "oper_state": "up"} for p in ports]

    def discover_all_interface_l3(self, executor: Any) -> dict[str, tuple[str, int]]:
        s = _session(executor)
        result: dict[str, tuple[str, int]] = {}
        for port, cidr in s.device.tables.get("interface_ip", {}).items():
            ip, prefix = _split_cidr(cidr)
            assert ip is not None and prefix is not None
            result[port] = (ip, prefix)
        return result

    def capture_interface_config(self, executor: Any, interface: str) -> dict[str, Any]:
        return {"interface": interface, "ip": None, "prefix_len": None, "mtu": 0}

    def capture_global_config(self, executor: Any) -> dict[str, Any]:
        return {"ip_forward": "1"}

    def wrap_session(self, commands: list[str]) -> list[str]:
        return list(commands)

    def save_command(self) -> str | None:
        return None

    def discover_peer_topology(self, executor: Any) -> dict[str, PeerInfo]:
        s = _session(executor)
        self._record("discover_peer_topology", s.device.hostname)
        return dict(s.device.neighbors)

    def discover_port_aliases(self, executor: Any) -> dict[str, str]:
        self._record("discover_port_aliases", _session(executor).device.hostname)
        return {}

    def discover_bgp_identity(self, executor: Any) -> BgpIdentity | None:
        return None

    def counters_present(self, executor: Any, ports: list[str]) -> bool:
        self._record("counters_present", _session(executor).device.hostname)
        return True

    def bundle_problems(self, executor: Any, bundles: dict[str, list[str]]) -> list[str]:
        s = _session(executor)
        self._record("bundle_problems", s.device.hostname)
        members = s.device.tables.get("bundle_member", {})
        return [
            f"{name}: {port} not in the bundle"
            for name, ports in bundles.items()
            for port in ports
            if f"{name}|{port}" not in members
        ]

    # -- state ------------------------------------------------------------

    def fetch_config_snapshot(self, executor: Any) -> dict[str, Any]:
        s = _session(executor)
        self._record("fetch_config_snapshot", s.device.hostname)
        return s.device.snapshot()

    def discover_desired_scope(self, executor: Any, desired: NodeDesiredState) -> LiveNodeState:
        self._record("discover_desired_scope", desired.node)
        return self._scope(_session(executor).device.snapshot(), desired)

    def scope_from_snapshot(
        self, snapshot: dict[str, Any], desired: NodeDesiredState
    ) -> LiveNodeState:
        self._record("scope_from_snapshot", desired.node)
        return self._scope(snapshot, desired)

    @staticmethod
    def _scope(tables: dict[str, Any], desired: NodeDesiredState) -> LiveNodeState:
        """What `desired` owns, read from a store (never anything else)."""

        def get(table: str) -> dict[str, str]:
            entries: dict[str, str] = tables.get(table, {})
            return entries

        interfaces = {}
        for want in desired.interfaces:
            ip, prefix = _split_cidr(get("interface_ip").get(want.name))
            mtu = get("interface_mtu").get(want.name)
            interfaces[want.name] = DesiredInterface(
                name=want.name,
                mtu=int(mtu) if mtu is not None else None,
                admin_up=get("interface_admin").get(want.name, "up") == "up",
                ip=ip,
                prefix_len=prefix,
            )
        members = [
            DesiredVlanMember(vlan=m.vlan, port=m.port, tagged=mode == "tagged")
            for m in desired.vlan_members
            if (mode := get("vlan_member").get(f"{m.vlan}|{m.port}")) is not None
        ]
        svis = []
        for svi in desired.svis:
            ip, prefix = _split_cidr(get("svi").get(f"Vlan{svi.vlan}"))
            if ip is not None and prefix is not None:
                svis.append(DesiredSvi(vlan=svi.vlan, ip=ip, prefix_len=prefix))
        ours = {p for b in desired.bundles for p in b.members}
        l2_ports = {m.port for m in desired.vlan_members} | ours
        port_bundles = {
            port: name
            for key in get("bundle_member")
            for name, port in [key.split("|", 1)]
            if port in ours
        }
        bundles = {
            name: LiveBundle(
                fields=json.loads(get("bundle")[name]),
                members=sorted(
                    k.split("|", 1)[1] for k in get("bundle_member") if k.startswith(f"{name}|")
                ),
            )
            for name in set(port_bundles.values())
            if name in get("bundle")
        }
        port_vlans: dict[str, list[DesiredVlanMember]] = {}
        for key, mode in get("vlan_member").items():
            vid, port = key.split("|", 1)
            if port in ours:
                port_vlans.setdefault(port, []).append(
                    DesiredVlanMember(vlan=int(vid), port=port, tagged=mode == "tagged")
                )
        return LiveNodeState(
            interfaces=interfaces,
            vlans=[v for v in desired.vlans if str(v) in get("vlan")],
            vlan_members=members,
            svis=svis,
            qos_live={},
            router_interfaces={
                p: LiveRouterInterface(**json.loads(v))
                for p, v in get("router_interface").items()
                if p in l2_ports
            },
            port_bundles=port_bundles,
            bundles=bundles,
            bundle_names=sorted(get("bundle")),
            port_vlans=port_vlans,
        )

    def qos_overlay(self, desired: NodeDesiredState) -> dict[str, dict[str, Any]] | None:
        self._record("qos_overlay", desired.node)
        return None

    def counter_poll_overlay(self, desired: NodeDesiredState) -> dict[str, dict[str, Any]] | None:
        self._record("counter_poll_overlay", desired.node)
        return None

    # -- plans --------------------------------------------------------------

    def plan_merge_commands(self, diff: StateDiff, desired: NodeDesiredState) -> MergeCommandPlan:
        self._record("plan_merge_commands", desired.node)
        return self._plan(diff.ops)

    @staticmethod
    def _plan(ops: list[MergeOp], *, undo: bool = False) -> MergeCommandPlan:
        verb = "undo" if undo else "fake"
        return MergeCommandPlan(
            commands=[f"{verb} {op.kind} {op.table} {op.key} {op.after}" for op in ops],
            native={"ops": [op.model_dump() for op in ops], "undo": undo},
            save=False,
        )

    def generate_teardown_commands(
        self, applied_ops: list[MergeOp], baseline: dict[str, Any]
    ) -> MergeCommandPlan:
        self._record("generate_teardown_commands")
        return self._plan(list(reversed(applied_ops)), undo=True)

    def plan_batches(self, plan: MergeCommandPlan) -> list[list[str]]:
        self._record("plan_batches")
        return [list(plan.commands)] if plan.commands else []

    def apply_plan(self, session: Any, plan: MergeCommandPlan) -> None:
        s = _session(session)
        self._record("apply_plan", s.device.hostname)
        for batch in self.plan_batches(plan):
            s.execute_batch(batch)
        native = plan.native or {}
        for raw in native.get("ops", []):
            op = MergeOp.model_validate(raw)
            if (op.table, op.key) in s.device.drop_on_apply:
                s.device.drop_on_apply.discard((op.table, op.key))
                continue
            _apply(s.device.tables, op, undo=bool(native.get("undo")))

    def render_replace_config(
        self, baseline: dict[str, Any], desired: NodeDesiredState
    ) -> dict[str, Any]:
        """`baseline` with the desired state's owned objects laid over it."""
        self._record("render_replace_config", desired.node)
        tables: Tables = copy.deepcopy(baseline)
        diff = compute_state_diff(desired, self._scope(tables, desired), force=True)
        for op in diff.ops:
            _apply(tables, op)
        return {t: entries for t, entries in sorted(tables.items()) if entries}

    def apply_replace(self, session: Any, document: dict[str, Any]) -> None:
        s = _session(session)
        self._record("apply_replace", s.device.hostname)
        s.device.tables = copy.deepcopy(document)

    # -- attestation ----------------------------------------------------------

    def owned_snapshot_keys(self, desired: NodeDesiredState) -> set[str]:
        self._record("owned_snapshot_keys", desired.node)
        keys = {f"vlan|{v}" for v in desired.vlans}
        keys |= {f"vlan_member|{m.vlan}|{m.port}" for m in desired.vlan_members}
        keys |= {f"svi|Vlan{s.vlan}" for s in desired.svis}
        for i in desired.interfaces:
            keys |= {f"interface_mtu|{i.name}", f"interface_admin|{i.name}"}
            if i.ip is not None:
                keys.add(f"interface_ip|{i.name}")
        for b in desired.bundles:
            keys.add(f"bundle|{b.name}")
            keys |= {f"bundle_member|{b.name}|{p}" for p in b.members}
        return keys

    def _split(
        self, left: dict[str, Any], right: dict[str, Any], desired: NodeDesiredState
    ) -> tuple[list[str], list[str]]:
        owned = self.owned_snapshot_keys(desired)
        mine: list[str] = []
        other: list[str] = []
        for table in sorted(set(left) | set(right)):
            for key in sorted(set(left.get(table, {})) | set(right.get(table, {}))):
                a, b = left.get(table, {}).get(key), right.get(table, {}).get(key)
                if a != b:
                    line = f"{table}|{key}: {a!r} -> {b!r}"
                    (mine if f"{table}|{key}" in owned else other).append(line)
        return mine, other

    def scoped_diff(
        self, baseline: dict[str, Any], post: dict[str, Any], desired: NodeDesiredState
    ) -> tuple[list[str], list[str]]:
        self._record("scoped_diff", desired.node)
        return self._split(baseline, post, desired)

    def attest_owned(
        self, post: dict[str, Any], target: dict[str, Any], desired: NodeDesiredState
    ) -> AttestationResult:
        self._record("attest_owned", desired.node)
        mine, other = self._split(post, target, desired)
        return AttestationResult(scope="owned", diff_lines=mine, info_lines=other)

    # -- bundles ----------------------------------------------------------------

    def bundle_name(self, members: list[str]) -> str:
        self._record("bundle_name")
        return f"bond{min(int(''.join(filter(str.isdigit, m)) or 0) for m in members)}"

    def next_bundle_name(self, default: str, taken: set[str]) -> str:
        self._record("next_bundle_name")
        n = int(default.removeprefix("bond"))
        while f"bond{n}" in taken:
            n += 1
        return f"bond{n}"


FAKENOS_DEFINITION = NosDefinition(
    vendor="fabricgym", name="fakenos", kind="fakenos", driver=FakeNosDriver
)
