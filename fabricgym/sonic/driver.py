"""SONiC NOS driver — manages configuration via SONiC CLI commands."""

from __future__ import annotations

import ast
import json
import re
from typing import TYPE_CHECKING, Any, cast

import structlog

from fabricgym.fabric import (
    BgpdUnreachable,
    BgpIdentity,
    DriverCapabilities,
    LiveNodeState,
    MergeCommandPlan,
    MergeOp,
    NodeDesiredState,
    PeerInfo,
    StateDiff,
    SwitchReadsDefault,
    parse_lldpctl_json,
    port_number,
    require_ssh,
)
from fabricgym.sonic import apply as sonic_apply
from fabricgym.sonic import attest as sonic_attest
from fabricgym.sonic import counter_poll as sonic_counter_poll
from fabricgym.sonic import ecn as sonic_ecn
from fabricgym.sonic import qos as sonic_qos
from fabricgym.sonic import reads as sonic_reads
from fabricgym.sonic import state as sonic_state

if TYPE_CHECKING:
    from collections.abc import Mapping

    from fabricgym.fabric import (
        AdminChange,
        AttestationResult,
        CounterPollIntervals,
        Credential,
        EcnMarking,
        NodeSession,
        NtpStatus,
        OctetReading,
        PortMtu,
        PortState,
        RoutingSummary,
    )

logger = structlog.get_logger(__name__)


_MAX_BUNDLE_NUMBER = 9999


class SONiCDriver(SwitchReadsDefault):
    """NOS driver for SONiC switches using SONiC CLI commands."""

    capabilities = DriverCapabilities(
        desired_state=True,
        bundles=True,
        strict=True,
        qos_vocabularies=frozenset({"roce-lossless"}),
        counter_poll_ranges_ms=sonic_counter_poll.RANGES_MS,
    )

    def open_session(self, *, host: str, credential: Credential, vrf: str | None) -> NodeSession:
        """Open an SSH session; it connects on first use. Refuses a non-SSH credential."""
        from fabricgym.fabric import open_ssh_session

        return open_ssh_session("sonic", host=host, credential=credential, vrf=vrf)

    def detect_version(self, executor: NodeSession) -> str:
        """Return the SONiC version string from ``show version``."""
        executor = require_ssh(executor)
        result = executor.execute_single("show version")
        return str(result.stdout).strip()

    def validate_version(self, detected: str, expected: str) -> list[str]:
        """Return errors if *expected* version string is not found in *detected*.

        Supports partial matching — e.g., "202305" matches "SONiC.202305.1".
        An empty *expected* string means no constraint (no errors returned).
        """
        if not expected:
            return []
        if expected in detected:
            return []
        return [f"Expected SONiC version '{expected}' not found in detected version: '{detected}'"]

    def discover_interfaces(self, executor: NodeSession) -> list[dict]:
        """Parse ``show interface status`` and return Ethernet interfaces."""
        executor = require_ssh(executor)
        result = executor.execute_single("show interface status")
        output = str(result.stdout).strip()
        if not output:
            return []

        interfaces: list[dict] = []
        for line in output.splitlines():
            # Strip leading whitespace and skip header/separator lines
            stripped = line.strip()
            if not stripped or stripped.startswith("Interface") or stripped.startswith("-"):
                continue
            # First token is the interface name
            parts = stripped.split()
            if not parts:
                continue
            name = parts[0]
            if not name.startswith("Ethernet"):
                continue
            # Columns: Interface, Lanes, Speed, MTU, FEC, Alias, Vlan, Oper, Admin, ...
            # We need Oper (index 7) and Admin (index 8) when all columns present,
            # but column count can vary. Use heuristic: last two word-columns before
            # optional trailing columns are Admin, and second-to-last-before-that is Oper.
            # More robustly: oper is parts[-3] or parts[7], admin is parts[-2] or parts[8]
            # given the known column order. Use len-based fallback.
            oper_state: str | None = None
            admin_state: str | None = None
            if len(parts) >= 9:
                oper_state = parts[7]
                admin_state = parts[8]
            elif len(parts) >= 3:
                admin_state = parts[-1]
                oper_state = parts[-2] if len(parts) >= 4 else None

            entry: dict = {"name": name}
            if oper_state is not None:
                entry["oper_state"] = oper_state
            if admin_state is not None:
                entry["admin_state"] = admin_state
            interfaces.append(entry)

        return interfaces

    def _fetch_cfggen_data(self, executor: NodeSession, *, context: str) -> dict:
        """Run ``sonic-cfggen -d --print-data`` once and return the full dict.

        ``sonic-cfggen --print-data`` emits JSON on most builds and Python
        repr on a few; both shapes are tolerated. Unparseable output raises
        ``ValueError`` -- garbage from cfggen signals a broken sonic toolchain,
        not absence of data, so we fail loudly. *context* is folded into the
        error to attribute the failure (single iface name vs. bulk probe).
        """
        executor = require_ssh(executor)
        result = executor.execute_single("sudo sonic-cfggen -d --print-data")
        raw = str(result.stdout).strip()
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            try:
                data = ast.literal_eval(raw)
            except (ValueError, SyntaxError) as exc:
                raise ValueError(
                    f"sonic-cfggen --print-data returned unparseable output "
                    f"for {context}: {raw[:200]}"
                ) from exc
        return data if isinstance(data, dict) else {}

    def _fetch_cfggen_interface_table(self, executor: NodeSession, *, context: str) -> dict:
        """Return the INTERFACE table from a full ``sonic-cfggen`` fetch."""
        data = self._fetch_cfggen_data(executor, context=context)
        return cast(dict, data.get("INTERFACE", {}))

    @staticmethod
    def _parse_cfggen_iface_key(key: str) -> tuple[str, tuple[str, int]] | None:
        """Decode a single ``"<iface>|<cidr>"`` key from cfggen's INTERFACE
        table into (iface, (ip, prefix_len)), or None when the key isn't an
        IPv4 entry (no ``|``, no prefix, IPv6, malformed)."""
        if "|" not in key:
            return None
        iface, _, cidr = key.partition("|")
        # Skip IPv6 (heuristic: colons present)
        if ":" in cidr:
            return None
        ip_part, _, prefix_str = cidr.partition("/")
        if not prefix_str:
            return None
        try:
            return iface, (ip_part, int(prefix_str))
        except ValueError:
            return None

    def discover_all_interface_l3(self, executor: NodeSession) -> dict[str, tuple[str, int]]:
        """One cfggen fetch → ``{iface: (ip, prefix_len)}`` for every L3 entry."""
        interface_table = self._fetch_cfggen_interface_table(executor, context="bulk probe")
        result: dict[str, tuple[str, int]] = {}
        for key in interface_table:
            if not isinstance(key, str):
                continue
            parsed = self._parse_cfggen_iface_key(key)
            if parsed is not None:
                iface, ip_prefix = parsed
                result[iface] = ip_prefix
        return result

    def capture_interface_config(self, executor: NodeSession, interface: str) -> dict:
        """Capture current IP, prefix length, MTU, and admin state for *interface*."""
        executor = require_ssh(executor)
        # Get IP from show ip interface
        ip_result = executor.execute_single(f"show ip interface {interface}")
        ip_output = str(ip_result.stdout)

        ip_addr: str | None = None
        prefix_len: int | None = None
        admin_state = "UNKNOWN"

        # Parse IP/prefix from output (e.g., "10.0.0.1/31")
        ip_match = re.search(r"(\d+\.\d+\.\d+\.\d+)/(\d+)", ip_output)
        if ip_match:
            ip_addr = ip_match.group(1)
            prefix_len = int(ip_match.group(2))

        # Parse admin state (e.g., "up/up" — first part is admin)
        admin_match = re.search(r"\b(up|down)/(up|down)\b", ip_output, re.IGNORECASE)
        if admin_match:
            admin_state = admin_match.group(1).lower()

        # Get MTU from show interface {interface}
        iface_result = executor.execute_single(f"show interface {interface}")
        iface_output = str(iface_result.stdout)

        mtu = 0
        mtu_match = re.search(r"MTU:\s*(\d+)", iface_output)
        if mtu_match:
            mtu = int(mtu_match.group(1))

        # If admin state not found in ip output, try interface output
        if admin_state == "UNKNOWN":
            admin_iface_match = re.search(r"Admin State:\s*(\S+)", iface_output, re.IGNORECASE)
            if admin_iface_match:
                admin_state = admin_iface_match.group(1).lower()

        return {
            "interface": interface,
            "ip": ip_addr,
            "prefix_len": prefix_len,
            "mtu": mtu,
            "admin_state": admin_state,
        }

    def capture_global_config(self, executor: NodeSession) -> dict:
        """Capture global network settings (ip_forward) via sysctl."""
        executor = require_ssh(executor)
        result = executor.execute_single("sudo sysctl net.ipv4.ip_forward")
        output = str(result.stdout).strip()
        # Format: "net.ipv4.ip_forward = 1"
        value_str = output.split("=")[-1].strip() if "=" in output else output
        return {"ip_forward": value_str == "1"}

    def wrap_session(self, commands: list[str]) -> list[str]:
        """Prefix commands with ``sudo`` unless already prefixed or a vtysh command."""
        wrapped: list[str] = []
        for cmd in commands:
            if cmd.startswith("sudo") or cmd.startswith("vtysh"):
                wrapped.append(cmd)
            else:
                wrapped.append(f"sudo {cmd}")
        return wrapped

    def save_command(self) -> str | None:
        """Return the SONiC config save command."""
        return "sudo config save -y"

    def discover_peer_topology(self, executor: NodeSession) -> dict[str, PeerInfo]:
        """Run `sudo lldpctl -f json` and return {local_iface: PeerInfo} for every neighbor."""
        executor = require_ssh(executor)
        result = executor.execute_single("sudo lldpctl -f json")
        return parse_lldpctl_json(str(result.stdout))

    def discover_port_aliases(self, executor: NodeSession) -> dict[str, str]:
        """Map each port's alias to its interface name, from CONFIG_DB's PORT table.

        SONiC's lldpmgrd advertises a port's alias (e.g. `fortyGigE0/0`) as its
        LLDP port id, so neighbors report this switch's ports by alias.
        """
        executor = require_ssh(executor)
        result = executor.execute_single("sonic-cfggen -d --var-json PORT")
        stdout = str(result.stdout or "").strip()
        if not stdout:
            return {}
        try:
            ports = json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"`sonic-cfggen -d --var-json PORT` did not return JSON: {stdout[:200]!r}"
            ) from exc
        return {
            attrs["alias"]: name
            for name, attrs in ports.items()
            if isinstance(attrs, dict) and isinstance(attrs.get("alias"), str)
        }

    def discover_bgp_identity(self, executor: NodeSession) -> "BgpIdentity | None":
        """Parse `vtysh -c "show running-config bgpd"` for ASN + router-id.

        Returns None when BGP is not configured (no `router bgp` block); raises
        BgpdUnreachable on `Failure to communicate ... bgpd` stderr.
        """
        executor = require_ssh(executor)
        result = executor.execute_single('vtysh -c "show running-config bgpd"')
        stderr = (result.stderr or "").strip()
        if "Failure to communicate" in stderr and "bgpd" in stderr:
            raise BgpdUnreachable(node=getattr(executor, "host", "<unknown>"), stderr=stderr)
        text = result.stdout or ""
        asn_match = re.search(r"^\s*router bgp\s+(\d+)\s*$", text, re.MULTILINE)
        if not asn_match:
            return None
        rid_match = re.search(r"^\s*bgp router-id\s+(\S+)\s*$", text, re.MULTILINE)
        if not rid_match:
            return None
        return BgpIdentity(asn=int(asn_match.group(1)), router_id=rid_match.group(1))

    def fetch_config_snapshot(self, executor: NodeSession) -> dict:
        """Return the full ``sonic-cfggen -d --print-data`` dict."""
        return self._fetch_cfggen_data(executor, context="config snapshot")

    def discover_desired_scope(
        self, executor: NodeSession, desired: NodeDesiredState
    ) -> LiveNodeState:
        """Scoped read of live state, restricted to `desired`'s ownership set."""
        data = self._fetch_cfggen_data(executor, context="desired-scope discovery")
        # What the counter-poll groups run with where CONFIG_DB is silent, so
        # cleanup can put it back (`counter_poll` module docstring).
        in_effect = None
        if desired.counter_poll is not None:
            entries = sonic_counter_poll.lacking(data, desired.counter_poll)
            if entries:
                text = sonic_reads.run(executor, sonic_counter_poll.in_effect_command(entries))
                in_effect = sonic_counter_poll.parse_in_effect(text, entries)
        return sonic_state.discover_desired_scope(data, desired, in_effect)

    def scoped_diff(
        self, baseline: dict[str, Any], post: dict[str, Any], desired: NodeDesiredState
    ) -> tuple[list[str], list[str]]:
        """config_db diff scoped by the ownership set; see `sonic_attest`."""
        return sonic_attest.scoped_configdb_diff(baseline, post, desired)

    def attest_owned(
        self, post: dict[str, Any], target: dict[str, Any], desired: NodeDesiredState
    ) -> AttestationResult:
        return sonic_attest.attest_owned(post, target, desired)

    def scope_from_snapshot(
        self, snapshot: dict[str, Any], desired: NodeDesiredState
    ) -> LiveNodeState:
        return sonic_state.discover_desired_scope(snapshot, desired)

    def owned_snapshot_keys(self, desired: NodeDesiredState) -> set[str]:
        return sonic_state.owned_configdb_keys(desired)

    def qos_overlay(self, desired: NodeDesiredState) -> dict[str, dict[str, Any]] | None:
        return (
            sonic_qos.flatten_overlay(sonic_qos.overlay_for(desired.qos)) if desired.qos else None
        )

    def counter_poll_overlay(self, desired: NodeDesiredState) -> dict[str, dict[str, Any]] | None:
        """FLEX_COUNTER_TABLE entries for the groups `desired.counter_poll` sets."""
        if desired.counter_poll is None:
            return None
        return dict(sonic_counter_poll.overlay_for(desired.counter_poll)) or None

    def discover_hostname(self, session: NodeSession) -> str:
        """The `hostname` command's output, first DNS label, lowercased."""
        session = require_ssh(session)
        return str(session.execute_single("hostname").stdout).split(".", 1)[0].strip().lower()

    def counters_present(self, executor: NodeSession, ports: list[str]) -> bool:
        """True when COUNTERS_DB has an entry for every port in `ports`."""
        executor = require_ssh(executor)
        return sonic_state.counters_present(executor, ports)

    def bundle_problems(self, executor: NodeSession, bundles: dict[str, list[str]]) -> list[str]:
        """Each bundle whose APPL_DB LAG state is not up, with its unselected members."""
        executor = require_ssh(executor)
        return sonic_state.bundle_problems(executor, bundles)

    def bundle_name(self, members: list[str]) -> str:
        """`PortChannel<N>`, N being the lowest member's numeric suffix."""
        return f"PortChannel{min(port_number(m) for m in members)}"

    def next_bundle_name(self, default: str, taken: set[str]) -> str:
        """The first free `PortChannel<N>` from `default`'s number up to 9999."""
        for number in range(port_number(default), _MAX_BUNDLE_NUMBER + 1):
            name = f"PortChannel{number}"
            if name not in taken:
                return name
        raise ValueError(
            f"no free PortChannel name from {default} up to PortChannel{_MAX_BUNDLE_NUMBER}"
        )

    def plan_merge_commands(self, diff: StateDiff, desired: NodeDesiredState) -> MergeCommandPlan:
        return sonic_state.plan_merge_commands(diff, desired)

    def plan_batches(self, plan: MergeCommandPlan) -> list[list[str]]:
        """Commands, then the config_db overlay via ``sonic-cfggen``, then ``config save``."""
        return sonic_apply.plan_batches(self, plan)

    def apply_plan(self, session: NodeSession, plan: MergeCommandPlan) -> None:
        """Push `plan_batches(plan)` one batch at a time."""
        sonic_apply.apply_plan(session, self, plan)

    def apply_replace(self, session: NodeSession, document: dict[str, Any]) -> None:
        """Write `document` to ``/etc/sonic/config_db.json`` and ``config reload -y``."""
        sonic_apply.apply_replace(session, self, document)

    def render_replace_config(self, baseline: dict, desired: NodeDesiredState) -> dict:
        return sonic_state.render_replace_config(baseline, desired)

    def generate_teardown_commands(
        self, applied_ops: list[MergeOp], baseline: dict
    ) -> MergeCommandPlan:
        return sonic_state.generate_teardown_commands(applied_ops, baseline)

    # --- switch reads (sources and parsers in `sonic_reads`) ---

    def set_admin_state(
        self, session: NodeSession, ports: list[str], up: bool
    ) -> list[AdminChange]:
        """One `config interface shutdown|startup` over the comma-joined ports; not saved."""
        return sonic_reads.set_admin_state(session, ports, up)

    def oper_state(self, session: NodeSession, ports: list[str]) -> list[PortState]:
        """Admin and oper columns of `show interfaces status`."""
        return sonic_reads.oper_state(session, ports)

    def bundles_of(self, session: NodeSession, ports: list[str]) -> dict[str, list[str]]:
        """PORTCHANNEL_MEMBER keys of CONFIG_DB: a member that left LACP is still listed."""
        return sonic_reads.bundles_of(session, ports)

    def ecn_marking(
        self, session: NodeSession, ports: list[str], queue: int
    ) -> dict[str, EcnMarking | None]:
        """CONFIG_DB `QUEUE|<port>|<q>` `wred_profile` per port, one command."""
        return sonic_ecn.ecn_marking(session, ports, queue)

    def set_ecn_mark_all(self, session: NodeSession, ports: list[str], queue: int) -> None:
        """Point the queues at the mark-all WRED profile, creating it if absent; one command."""
        sonic_ecn.set_ecn_mark_all(session, ports, queue)

    def restore_ecn_marking(
        self,
        session: NodeSession,
        ports: list[str],
        queue: int,
        prior: Mapping[str, EcnMarking | None],
    ) -> None:
        """Re-point or un-set each queue's `wred_profile`, then drop the profile if unused."""
        sonic_ecn.restore_ecn_marking(session, ports, queue, prior)

    def tx_octets(self, session: NodeSession, ports: list[str]) -> list[OctetReading]:
        """Each port's out-octets counter, every port read in one atomic COUNTERS_DB script."""
        return sonic_reads.tx_octets(session, ports)

    def counter_poll_intervals(self, session: NodeSession) -> CounterPollIntervals:
        """`counterpoll show`: PORT_STAT, QUEUE_WATERMARK_STAT, PG_WATERMARK_STAT."""
        return sonic_reads.counter_poll_intervals(session)

    def routing_summary(self, session: NodeSession, prefixes: list[str]) -> RoutingSummary:
        """`show bgp summary json`, then `show ip route <prefix> json` per prefix."""
        return sonic_reads.routing_summary(session, prefixes)

    def ecmp_width(self, session: NodeSession) -> int:
        """Configured `maximum-paths` (BGP IPv4 unicast); when absent, FRR's multipath limit from `show zebra`."""
        return sonic_reads.ecmp_width(session)

    def port_mtus(self, session: NodeSession, ports: list[str]) -> list[PortMtu]:
        """The PORT table's `mtu` as the IP MTU (SONiC applies it to switched frames too); no `mtu` raises."""
        return sonic_reads.port_mtus(session, ports)

    def ntp_synced(self, session: NodeSession) -> NtpStatus:
        """`ntpq -pn`, or `chronyc tracking` on images without ntpq."""
        return sonic_reads.ntp_synced(session)
