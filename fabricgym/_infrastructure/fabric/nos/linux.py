"""Linux NOS adapter — manages configuration via ip commands."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from fabricgym._domain.fabric.desired import (
    DesiredInterface,
    DesiredSvi,
    DesiredVlanMember,
    LiveNodeState,
    MergeOp,
    NodeDesiredState,
    StateDiff,
)
from fabricgym._infrastructure.fabric.attestation import AttestationResult, linux_scoped_diff
from fabricgym._infrastructure.fabric.lldp_parser import parse_lldpctl_json
from fabricgym._infrastructure.fabric.managed_ssh import require_ssh
from fabricgym._infrastructure.fabric.nos_adapter import MergeCommandPlan, NotSupportedByDriver
from fabricgym._infrastructure.fabric.nos_registry import (
    ClabImportRule,
    DriverCapabilities,
    NosDefinition,
    ProfileRow,
)
from fabricgym._infrastructure.fabric.switch_reads import SwitchReadsDefault

if TYPE_CHECKING:
    from fabricgym._domain.fabric.credentials import Credential
    from fabricgym._infrastructure.fabric.nos_adapter import BgpIdentity, NodeSession, PeerInfo

# Bridge conventions: one VLAN-filtering bridge per node, one VLAN
# subinterface per SVI. Kept as module-level parse/plan helpers (rather
# than methods) so each LinuxAdapter method stays under ~30 lines.
_BRIDGE = "br-fg"
_MERGE_TABLE_ORDER = [
    "vlan",
    "vlan_member",
    "interface_mtu",
    "interface_admin",
    "interface_ip",
    "svi",
    "qos",
]


def _parse_json_list(stdout: str) -> list[dict[str, Any]]:
    """Parse `ip -j` / `bridge -j` JSON array output; tolerate empty/malformed
    output (returns []) the same way `_parse_ip_json` does for addresses."""
    raw = (stdout or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    return [entry for entry in data if isinstance(entry, dict)]


def _first_ipv4(addr_entries: list[dict[str, Any]], ifname: str) -> tuple[str, int] | None:
    """First IPv4 (ip, prefix_len) for *ifname* in parsed `ip -j -4 addr show` output."""
    for entry in addr_entries:
        if entry.get("ifname") != ifname:
            continue
        for addr in entry.get("addr_info", []) or []:
            if not isinstance(addr, dict) or addr.get("family") != "inet":
                continue
            local = addr.get("local")
            prefixlen = addr.get("prefixlen")
            if isinstance(local, str) and isinstance(prefixlen, int):
                return local, prefixlen
    return None


def _discover_desired_scope(snapshot: dict[str, Any], desired: NodeDesiredState) -> LiveNodeState:
    """Project a `fetch_config_snapshot` dict down to the ownership set."""
    links = snapshot.get("links", [])
    addrs = snapshot.get("addrs", [])
    bridge_vlan = snapshot.get("bridge_vlan", [])
    links_by_name = {e["ifname"]: e for e in links if "ifname" in e}
    vlan_by_port = {e["ifname"]: e.get("vlans", []) for e in bridge_vlan if "ifname" in e}

    interfaces: dict[str, DesiredInterface] = {}
    for want in desired.interfaces:
        link = links_by_name.get(want.name)
        if link is None:
            continue
        ip_prefix = _first_ipv4(addrs, want.name)
        interfaces[want.name] = DesiredInterface(
            name=want.name,
            mtu=link.get("mtu"),
            admin_up="UP" in link.get("flags", []),
            ip=ip_prefix[0] if ip_prefix else None,
            prefix_len=ip_prefix[1] if ip_prefix else None,
        )

    desired_pairs = {(m.vlan, m.port) for m in desired.vlan_members}
    members: list[DesiredVlanMember] = []
    for port, vlans_on_port in vlan_by_port.items():
        for v in vlans_on_port:
            vid = v.get("vlan")
            if (vid, port) not in desired_pairs:
                continue
            flags = v.get("flags", [])
            tagged = not ("PVID" in flags or "Egress Untagged" in flags)
            members.append(DesiredVlanMember(vlan=vid, port=port, tagged=tagged))

    bridge_exists = _BRIDGE in links_by_name
    desired_vids = (
        set(desired.vlans) | {m.vlan for m in desired.vlan_members} | {s.vlan for s in desired.svis}
    )
    vlans: list[int] = []
    if bridge_exists:
        for vid in sorted(desired_vids):
            member_ports = {m.port for m in desired.vlan_members if m.vlan == vid}
            if any(
                any(v.get("vlan") == vid for v in vlan_by_port.get(port, []))
                for port in member_ports
            ):
                vlans.append(vid)

    svis: list[DesiredSvi] = []
    for want_svi in desired.svis:
        ip_prefix = _first_ipv4(addrs, f"{_BRIDGE}.{want_svi.vlan}")
        if ip_prefix is not None:
            svis.append(DesiredSvi(vlan=want_svi.vlan, ip=ip_prefix[0], prefix_len=ip_prefix[1]))

    return LiveNodeState(interfaces=interfaces, vlans=vlans, vlan_members=members, svis=svis)


def _plan_merge_commands(diff: StateDiff, desired: NodeDesiredState) -> MergeCommandPlan:
    """Translate a StateDiff into ordered `ip`/`bridge` commands. No overlay
    concept on Linux (that's a SONiC config_db-write mechanism); no save
    step either (Linux config lives only in the running kernel state)."""
    commands: list[str] = []
    ordered = sorted(diff.ops, key=lambda op: _MERGE_TABLE_ORDER.index(op.table))
    for op in ordered:
        if op.table == "vlan":
            commands.append(
                f"ip link add {_BRIDGE} type bridge vlan_filtering 1 2>/dev/null || true"
            )
            commands.append(f"ip link set {_BRIDGE} up")
        elif op.table == "vlan_member":
            vid, _, port = op.key.partition("|")
            commands.append(f"ip link set {port} master {_BRIDGE}")
            commands.append(f"ip link set {port} up")
            suffix = "" if op.after == "tagged" else " pvid untagged"
            commands.append(f"bridge vlan add dev {port} vid {vid}{suffix}")
        elif op.table == "interface_mtu":
            commands.append(f"ip link set {op.key} mtu {op.after}")
        elif op.table == "interface_admin":
            commands.append(f"ip link set {op.key} {op.after}")
        elif op.table == "interface_ip":
            if op.kind == "modify" and op.before:
                # `ip addr replace` only overwrites an exact prefix match, so a
                # forced modify (different before/after) would otherwise leave
                # both addresses on the interface; remove the stale one first.
                commands.append(f"ip addr del {op.before} dev {op.key} || true")
            commands.append(f"ip addr replace {op.after} dev {op.key}")
        elif op.table == "svi":
            vid = op.key.removeprefix("Vlan")
            svi_dev = f"{_BRIDGE}.{vid}"
            commands.append(
                f"ip link add link {_BRIDGE} name {svi_dev} type vlan id {vid} 2>/dev/null || true"
            )
            commands.append(f"ip link set {svi_dev} up")
            if op.kind == "modify" and op.before:
                commands.append(f"ip addr del {op.before} dev {svi_dev} || true")
            commands.append(f"ip addr replace {op.after} dev {svi_dev}")
        elif op.table == "qos":
            raise ValueError("qos profiles are not supported on linux nodes")
    return MergeCommandPlan(commands=commands, save=False)


def _teardown_commands(applied_ops: list[MergeOp], baseline: dict[str, Any]) -> MergeCommandPlan:
    """Undo `applied_ops` in reverse order; restore `before` on modifies.
    `baseline` is unused — Linux has no captured native config to fall back
    on beyond what each op already recorded in `before`."""
    commands: list[str] = []
    for op in reversed(applied_ops):
        if op.table == "svi":
            vid = op.key.removeprefix("Vlan")
            commands.append(f"ip link del {_BRIDGE}.{vid} || true")
        elif op.table == "vlan_member":
            vid, _, port = op.key.partition("|")
            if op.kind == "modify" and op.before:
                suffix = "" if op.before == "tagged" else " pvid untagged"
                commands.append(f"bridge vlan add dev {port} vid {vid}{suffix}")
            else:
                commands.append(f"bridge vlan del dev {port} vid {vid} || true")
                commands.append(f"ip link set {port} nomaster")
        elif op.table == "vlan":
            commands.append(f"ip link del {_BRIDGE} || true")
        elif op.table == "interface_ip":
            if op.kind == "modify" and op.before:
                # `ip addr replace` only overwrites an exact prefix match, so a
                # forced modify (different before/after) leaves both addresses
                # on the interface; remove the applied one before restoring.
                commands.append(f"ip addr del {op.after} dev {op.key} || true")
                commands.append(f"ip addr replace {op.before} dev {op.key}")
            else:
                commands.append(f"ip addr del {op.after} dev {op.key} || true")
        elif op.table == "interface_mtu":
            if op.before:
                commands.append(f"ip link set {op.key} mtu {op.before}")
        elif op.table == "interface_admin":
            if op.before:
                commands.append(f"ip link set {op.key} {op.before}")
        elif op.table == "qos":
            raise ValueError("qos profiles are not supported on linux nodes")
    return MergeCommandPlan(commands=commands, save=False)


class LinuxAdapter(SwitchReadsDefault):
    """NOS adapter for Linux hosts using iproute2 commands."""

    capabilities = DriverCapabilities(desired_state=True)

    def open_session(self, *, host: str, credential: Credential, vrf: str | None) -> NodeSession:
        """Open an SSH session; it connects on first use. Refuses a non-SSH credential."""
        from fabricgym._infrastructure.fabric.managed_ssh import open_ssh_session

        return open_ssh_session("linux", host=host, credential=credential, vrf=vrf)

    def detect_version(self, executor: NodeSession) -> str:
        """Return the kernel version string."""
        executor = require_ssh(executor)
        result = executor.execute_single("uname -r")
        return str(result.stdout).strip()

    def validate_version(self, detected: str, expected: str) -> list[str]:
        """Linux is lenient — always returns no errors."""
        return []

    def discover_interfaces(self, executor: NodeSession) -> list[dict]:
        """Parse ``ip -o link show`` output into interface dicts."""
        executor = require_ssh(executor)
        result = executor.execute_single("ip -o link show")
        output = result.stdout.strip()
        if not output:
            return []

        interfaces: list[dict] = []
        for line in output.splitlines():
            match = re.match(
                r"\d+:\s+(\S+):\s+<[^>]*>\s+mtu\s+(\d+)\s+.*state\s+(\S+)",
                line,
            )
            if match:
                interfaces.append(
                    {
                        "name": match.group(1),
                        "admin_state": match.group(3),
                        "mtu": int(match.group(2)),
                    }
                )
        return interfaces

    def discover_all_interface_l3(self, executor: NodeSession) -> dict[str, tuple[str, int]]:
        """One ``ip -j -4 addr show`` fetch → ``{ifname: (ip, prefix_len)}``."""
        executor = require_ssh(executor)
        result = executor.execute_single("ip -j -4 addr show")
        return self._parse_ip_json(result.stdout)

    @staticmethod
    def _parse_ip_json(stdout: str) -> dict[str, tuple[str, int]]:
        """Parse iproute2 ``-j`` JSON; return one entry per ifname that has an
        IPv4 address. Malformed/empty output → empty dict (iproute2 across
        distros has enough quirks that silent absence beats raising)."""
        raw = (stdout or "").strip()
        if not raw or raw == "[]":
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        if not isinstance(data, list):
            return {}
        out: dict[str, tuple[str, int]] = {}
        for entry in data:
            if not isinstance(entry, dict):
                continue
            ifname = entry.get("ifname")
            if not isinstance(ifname, str) or ifname in out:
                continue
            for addr in entry.get("addr_info", []) or []:
                if not isinstance(addr, dict):
                    continue
                if addr.get("family") != "inet":
                    continue
                local = addr.get("local")
                prefixlen = addr.get("prefixlen")
                if isinstance(local, str) and isinstance(prefixlen, int):
                    out[ifname] = (local, prefixlen)
                    break
        return out

    def capture_interface_config(self, executor: NodeSession, interface: str) -> dict:
        """Capture current IP, prefix length, MTU, and admin state."""
        executor = require_ssh(executor)
        result = executor.execute_single(f"ip addr show dev {interface}")
        output = result.stdout

        # Parse admin state from the first line
        state_match = re.search(r"state\s+(\S+)", output)
        admin_state = state_match.group(1) if state_match else "UNKNOWN"

        # Parse MTU
        mtu_match = re.search(r"mtu\s+(\d+)", output)
        mtu = int(mtu_match.group(1)) if mtu_match else 0

        # Parse IP
        ip_match = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)/(\d+)", output)
        ip_addr: str | None = None
        prefix_len: int | None = None
        if ip_match:
            ip_addr = ip_match.group(1)
            prefix_len = int(ip_match.group(2))

        return {
            "interface": interface,
            "ip": ip_addr,
            "prefix_len": prefix_len,
            "mtu": mtu,
            "admin_state": admin_state,
        }

    def capture_global_config(self, executor: NodeSession) -> dict:
        """Capture global network settings (ip_forward)."""
        executor = require_ssh(executor)
        result = executor.execute_single("sysctl net.ipv4.ip_forward")
        output = result.stdout.strip()
        # Format: "net.ipv4.ip_forward = 1"
        value = output.split("=")[-1].strip() if "=" in output else output
        return {"ip_forward": value}

    def wrap_session(self, commands: list[str]) -> list[str]:
        """Linux needs no session wrapping — return commands as-is."""
        return commands

    def save_command(self) -> str | None:
        """Linux has no persistent save command."""
        return None

    def discover_peer_topology(self, executor: NodeSession) -> dict[str, PeerInfo]:
        """Run `sudo lldpctl -f json` and return {local_iface: PeerInfo} for every neighbor.

        Linux runs the same lldpd implementation as SONiC, so the JSON shape
        is identical and the parser is shared with the SONiC adapter.
        """
        executor = require_ssh(executor)
        result = executor.execute_single("sudo lldpctl -f json")
        return parse_lldpctl_json(str(result.stdout))

    def discover_port_aliases(self, executor: NodeSession) -> dict[str, str]:
        """No aliases: lldpd on Linux advertises the interface name itself."""
        return {}

    def discover_bgp_identity(self, executor: NodeSession) -> "BgpIdentity | None":
        """Parse `vtysh -c "show running-config bgpd"` for ASN + router-id.

        Linux-with-FRR runs the same vtysh; tolerate missing-vtysh as
        "no BGP". Same parser as SONiC since the FRR profile shells out
        the same way.
        """
        executor = require_ssh(executor)
        from fabricgym._infrastructure.fabric.nos_adapter import BgpdUnreachable, BgpIdentity

        result = executor.execute_single('vtysh -c "show running-config bgpd" 2>&1 || true')
        stderr = (result.stderr or "").strip()
        text = result.stdout or ""
        if "Failure to communicate" in (text + stderr) and "bgpd" in (text + stderr):
            raise BgpdUnreachable(
                node=getattr(executor, "host", "<unknown>"), stderr=stderr or text
            )
        asn_match = re.search(r"^\s*router bgp\s+(\d+)\s*$", text, re.MULTILINE)
        if not asn_match:
            return None
        rid_match = re.search(r"^\s*bgp router-id\s+(\S+)\s*$", text, re.MULTILINE)
        if not rid_match:
            return None
        return BgpIdentity(asn=int(asn_match.group(1)), router_id=rid_match.group(1))

    def fetch_config_snapshot(self, executor: NodeSession) -> dict:
        """Return `{"links", "addrs", "bridge_vlan"}`, each parsed `ip -j` / `bridge -j` JSON."""
        executor = require_ssh(executor)
        return {
            "links": _parse_json_list(str(executor.execute_single("ip -j link show").stdout)),
            "addrs": _parse_json_list(str(executor.execute_single("ip -j -4 addr show").stdout)),
            "bridge_vlan": _parse_json_list(
                str(executor.execute_single("bridge -j vlan show").stdout)
            ),
        }

    def discover_desired_scope(
        self, executor: NodeSession, desired: NodeDesiredState
    ) -> LiveNodeState:
        """Scoped read of live state, restricted to `desired`'s ownership set."""
        return _discover_desired_scope(self.fetch_config_snapshot(executor), desired)

    def plan_merge_commands(self, diff: StateDiff, desired: NodeDesiredState) -> MergeCommandPlan:
        return _plan_merge_commands(diff, desired)

    def plan_batches(self, plan: MergeCommandPlan) -> list[list[str]]:
        """Pre-commands and commands as one batch, then the save command (none on Linux)."""
        batches: list[list[str]] = []
        combined = plan.pre_commands + plan.commands
        if combined:
            batches.append(self.wrap_session(combined))
        if plan.save:
            save_cmd = self.save_command()
            if save_cmd:
                batches.append([save_cmd])
        return batches

    def apply_plan(self, session: NodeSession, plan: MergeCommandPlan) -> None:
        """Push `plan_batches(plan)` one batch at a time."""
        executor = require_ssh(session)
        for batch in self.plan_batches(plan):
            executor.execute_batch(batch)

    def apply_replace(self, session: NodeSession, document: dict[str, Any]) -> None:
        raise NotSupportedByDriver("apply_replace")

    def render_replace_config(self, baseline: dict, desired: NodeDesiredState) -> dict:
        # Linux convergence is forced merge over the declared scope under both
        # policies; there is no rendered whole-file target (the deployer
        # handles it).
        raise NotSupportedByDriver("render_replace_config")

    def generate_teardown_commands(
        self, applied_ops: list[MergeOp], baseline: dict
    ) -> MergeCommandPlan:
        return _teardown_commands(applied_ops, baseline)

    def scoped_diff(
        self, baseline: dict[str, Any], post: dict[str, Any], desired: NodeDesiredState
    ) -> tuple[list[str], list[str]]:
        """Per-device diff of the links, addrs and bridge_vlan sections."""
        return linux_scoped_diff(baseline, post, desired)

    def attest_owned(
        self, post: dict[str, Any], target: dict[str, Any], desired: NodeDesiredState
    ) -> AttestationResult:
        raise NotSupportedByDriver("attest_owned")

    def scope_from_snapshot(
        self, snapshot: dict[str, Any], desired: NodeDesiredState
    ) -> LiveNodeState:
        raise NotSupportedByDriver("scope_from_snapshot")

    def owned_snapshot_keys(self, desired: NodeDesiredState) -> set[str]:
        raise NotSupportedByDriver("owned_snapshot_keys")

    def qos_overlay(self, desired: NodeDesiredState) -> dict[str, dict[str, Any]] | None:
        return None

    def counter_poll_overlay(self, desired: NodeDesiredState) -> dict[str, dict[str, Any]] | None:
        return None

    def discover_hostname(self, session: NodeSession) -> str:
        """The `hostname` command's output, first DNS label, lowercased."""
        session = require_ssh(session)
        return str(session.execute_single("hostname").stdout).split(".", 1)[0].strip().lower()

    def counters_present(self, executor: NodeSession, ports: list[str]) -> bool:
        """Kernel netdev counters exist as soon as the device does — always True."""
        return True

    def bundle_problems(self, executor: NodeSession, bundles: dict[str, list[str]]) -> list[str]:
        """Linux nodes get no bundles from deploy, so there is nothing to check."""
        return []

    def bundle_name(self, members: list[str]) -> str:
        raise NotSupportedByDriver("bundle_name")

    def next_bundle_name(self, default: str, taken: set[str]) -> str:
        raise NotSupportedByDriver("next_bundle_name")


LINUX_DEFINITION = NosDefinition(
    vendor="fabricgym",
    name="linux",
    kind="linux",
    driver=LinuxAdapter,
    profile_rows=(
        ProfileRow("linux", "spine", frozenset({"bird-bgp"}), "netshoot-router-bgp"),
        ProfileRow("linux", "leaf", frozenset({"bird-bgp"}), "netshoot-router-bgp"),
        ProfileRow("linux", "spine", frozenset({"bird-bgp-fast"}), "netshoot-router-bgp-fast"),
        ProfileRow("linux", "leaf", frozenset({"bird-bgp-fast"}), "netshoot-router-bgp-fast"),
        ProfileRow("linux", "spine", frozenset(), "netshoot-router"),
        ProfileRow("linux", "leaf", frozenset(), "netshoot-router"),
        ProfileRow("linux", "host", frozenset(), "netshoot-host"),
    ),
    clab_import=(ClabImportRule("linux", "linux"),),
)
"""The Linux host NOS, registered under ``fabricgym.nos``."""
