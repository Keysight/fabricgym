"""SONiC switch reads: the commands, and parsers from their output to core's read values.

The parsers are tested on output recorded from a sonic-vm node
(tests/unit/sonic/fixtures/reads/README.md names each command and the image).
"""

from __future__ import annotations

import ipaddress
import json
import re
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from fabricgym.fabric import (
    AdminChange,
    BgpSession,
    CounterPollIntervals,
    NtpStatus,
    OctetReading,
    PortMtu,
    PortState,
    RoutingSummary,
    port_number,
    require_ssh,
)

if TYPE_CHECKING:
    import subprocess

    from fabricgym.fabric import NodeSession

STATUS_COMMAND = "show interfaces status"
COUNTERPOLL_COMMAND = "counterpoll show"
BGP_SUMMARY_COMMAND = 'vtysh -c "show bgp summary json"'
RUNNING_CONFIG_COMMAND = 'vtysh -c "show running-config"'
ZEBRA_COMMAND = 'vtysh -c "show zebra"'
PORTCHANNEL_MEMBERS_COMMAND = "sonic-db-cli CONFIG_DB KEYS 'PORTCHANNEL_MEMBER|*'"
PORT_TABLE_COMMAND = "sonic-cfggen -d --var-json PORT"
NTPQ_COMMAND = "ntpq -pn"
CHRONYC_COMMAND = "chronyc tracking"

ADMIN_POLL_INTERVAL_S = 0.2
ADMIN_DEADLINE_S = 10.0

# What `show interfaces status` and the config CLI accept as a port name; it
# keeps a name from reaching the shell as anything but one word.
_PORT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9/_.:-]*$")

# Ethernet frame overhead SONiC adds to the PORT mtu (an IP MTU): the
# 14-byte Ethernet header. SONiC applies the port MTU to switched traffic too.
_FRAME_OVERHEAD = 14


def run(session: NodeSession, command: str) -> str:
    """Run *command*; its stdout, or RuntimeError naming the command and its stderr."""
    result: subprocess.CompletedProcess = require_ssh(session).execute_single(command)
    if result.returncode != 0:
        raise RuntimeError(
            f"`{command}` exited {result.returncode}: {(result.stderr or '').strip()}"
        )
    return str(result.stdout or "")


def check_ports(ports: list[str]) -> None:
    """Refuse a port name that is not one plain word."""
    bad = [p for p in ports if not _PORT_NAME.match(p)]
    if bad:
        raise ValueError(f"not a port name: {', '.join(repr(p) for p in bad)}")


def _pick(found: dict, ports: list[str], what: str) -> list:
    missing = [p for p in ports if p not in found]
    if missing:
        raise ValueError(f"{what} has no port {', '.join(missing)}")
    return [found[p] for p in ports]


# --- show interfaces status ------------------------------------------------------


def parse_interfaces_status(text: str) -> dict[str, PortState]:
    """`show interfaces status` → {port: PortState}, columns located by the dash rule under the header."""
    lines = text.splitlines()
    rule = next((i for i, line in enumerate(lines) if line.lstrip().startswith("---")), None)
    if rule is None or rule == 0:
        raise ValueError(f"`{STATUS_COMMAND}` output has no header: {text[:200]!r}")
    spans = [m.span() for m in re.finditer(r"-+", lines[rule])]
    header = lines[rule - 1]

    def cell(line: str, span: tuple[int, int]) -> str:
        start, end = span
        return line[start:end].strip()

    names = [cell(header, s) for s in spans]
    try:
        port_col, oper_col, admin_col = (
            spans[names.index("Interface")],
            spans[names.index("Oper")],
            spans[names.index("Admin")],
        )
    except ValueError as exc:
        raise ValueError(
            f"`{STATUS_COMMAND}` header lacks Interface/Oper/Admin: {header!r}"
        ) from exc
    states: dict[str, PortState] = {}
    for line in lines[rule + 1 :]:
        port = cell(line, port_col)
        if not port:
            continue
        states[port] = PortState(
            port=port,
            admin_up=_up(cell(line, admin_col), port, "Admin"),
            oper_up=_up(cell(line, oper_col), port, "Oper"),
        )
    return states


def _up(value: str, port: str, column: str) -> bool:
    if value not in ("up", "down"):
        raise ValueError(f"`{STATUS_COMMAND}`: {port} {column} is {value!r}, not up or down")
    return value == "up"


def oper_state(session: NodeSession, ports: list[str]) -> list[PortState]:
    return _pick(
        parse_interfaces_status(run(session, STATUS_COMMAND)), ports, f"`{STATUS_COMMAND}`"
    )


def set_admin_state(session: NodeSession, ports: list[str], up: bool) -> list[AdminChange]:
    """One `config interface shutdown|startup` over the comma-joined ports, then poll until done.

    A port is done when `show interfaces status` shows the new admin state;
    its completion time is when that poll returned. Not saved to the startup
    config, so a reboot undoes it.
    """
    if not ports:
        return []
    check_ports(ports)
    verb = "startup" if up else "shutdown"
    run(session, f"sudo config interface {verb} {','.join(ports)}")
    completed: dict[str, datetime] = {}
    deadline = time.monotonic() + ADMIN_DEADLINE_S
    while True:
        states = parse_interfaces_status(run(session, STATUS_COMMAND))
        now = datetime.now(UTC)
        for port in ports:
            state = states.get(port)
            if port not in completed and state is not None and state.admin_up == up:
                completed[port] = now
        pending = [p for p in ports if p not in completed]
        if not pending:
            return [AdminChange(port=p, completed_at=completed[p]) for p in ports]
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"`config interface {verb}`: {', '.join(pending)} not admin "
                f"{'up' if up else 'down'} after {ADMIN_DEADLINE_S:g} s"
            )
        time.sleep(ADMIN_POLL_INTERVAL_S)


# --- bundle membership ---------------------------------------------------------------


def parse_portchannel_members(text: str) -> dict[str, list[str]]:
    """Members per bundle from CONFIG_DB keys, one `PORTCHANNEL_MEMBER|<bundle>|<port>` per line."""
    bundles: dict[str, list[str]] = {}
    for line in text.splitlines():
        parts = line.strip().split("|")
        if len(parts) == 3 and parts[0] == "PORTCHANNEL_MEMBER":
            bundles.setdefault(parts[1], []).append(parts[2])
    return {name: sorted(members, key=port_number) for name, members in bundles.items()}


def bundles_of(session: NodeSession, ports: list[str]) -> dict[str, list[str]]:
    """Each bundle holding any of *ports*, with all its members; read from CONFIG_DB in one call."""
    check_ports(ports)
    asked = set(ports)
    return {
        name: members
        for name, members in parse_portchannel_members(
            run(session, PORTCHANNEL_MEMBERS_COMMAND)
        ).items()
        if asked.intersection(members)
    }


# --- tx octets ---------------------------------------------------------------------

# One Lua script reads every port's counter inside COUNTERS_DB, so all ports
# are read at one instant (a rate check compares ports). It prints the port
# name and its SAI_PORT_STAT_IF_OUT_OCTETS on alternate lines; an empty value
# is a port with no counter. `portstat -j` has no byte count (its TX_OK is
# packets), so the counter is read where portstat reads it.
_OUT_OCTETS_LUA = (
    "local r={} for _,p in ipairs(ARGV) do "
    'local o=redis.call("HGET","COUNTERS_PORT_NAME_MAP",p) '
    'local v=false if o then v=redis.call("HGET","COUNTERS:"..o,"SAI_PORT_STAT_IF_OUT_OCTETS") end '
    'table.insert(r,p) table.insert(r,v or "") end return r'
)


def out_octets_command(ports: list[str]) -> str:
    check_ports(ports)
    return f"sonic-db-cli COUNTERS_DB EVAL '{_OUT_OCTETS_LUA}' 0 {' '.join(ports)}"


def parse_out_octets(text: str) -> dict[str, int | None]:
    """The script's alternating name/value lines → {port: octets, None when the port has no counter}."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if len(lines) % 2:
        raise ValueError(f"out-octets script printed an odd number of lines: {text[:200]!r}")
    return {
        name.strip(): int(value) if value.strip() else None
        for name, value in zip(lines[::2], lines[1::2], strict=True)
    }


def tx_octets(session: NodeSession, ports: list[str]) -> list[OctetReading]:
    """Every port's out-octets in one command; `read_at` is when it returned.

    The value is COUNTERS_DB's, refreshed every PORT_STAT poll interval, so it
    can trail `read_at` by up to one interval.
    """
    if not ports:
        return []
    output = run(session, out_octets_command(ports))
    read_at = datetime.now(UTC)
    counters = {p: v for p, v in parse_out_octets(output).items() if v is not None}
    missing = [p for p in ports if p not in counters]
    if missing:
        raise ValueError(f"COUNTERS_DB has no out-octets counter for {', '.join(missing)}")
    return [OctetReading(port=p, tx_octets=counters[p], read_at=read_at) for p in ports]


# --- counterpoll show -------------------------------------------------------------


def parse_counterpoll_rows(text: str) -> dict[str, int | None]:
    """`counterpoll show` → {group: interval ms, None when disabled}.

    The interval column reads `default (1000)` or `1000`; the status column
    `enable` or `disable`. Any other status, or an enabled row without an
    interval, raises ValueError.
    """
    rows: dict[str, int | None] = {}
    for line in text.splitlines():
        fields = re.split(r"\s{2,}", line.strip())
        if len(fields) < 3 or not re.fullmatch(r"[A-Z][A-Z0-9_]*", fields[0]):
            continue
        group, interval_text, status = fields[0], fields[1], fields[2].lower()
        if status == "disable":
            rows[group] = None
            continue
        interval = re.fullmatch(r"(?:default \()?(\d+)\)?", interval_text)
        if status != "enable" or interval is None:
            raise ValueError(f"`{COUNTERPOLL_COMMAND}`: cannot read row {line.strip()!r}")
        rows[group] = int(interval.group(1))
    return rows


_COUNTER_GROUPS = ("PORT_STAT", "QUEUE_WATERMARK_STAT", "PG_WATERMARK_STAT")


def counter_poll_intervals(session: NodeSession) -> CounterPollIntervals:
    """The three groups' intervals; a group missing from the output raises ValueError."""
    rows = parse_counterpoll_rows(run(session, COUNTERPOLL_COMMAND))
    missing = [g for g in _COUNTER_GROUPS if g not in rows]
    if missing:
        raise ValueError(f"`{COUNTERPOLL_COMMAND}` has no row for {', '.join(missing)}")
    port, queue, pg = (rows[g] for g in _COUNTER_GROUPS)
    return CounterPollIntervals(port_ms=port, queue_watermark_ms=queue, pg_watermark_ms=pg)


# --- routing ---------------------------------------------------------------------


def _json(text: str, command: str) -> dict:
    try:
        data = json.loads(text.strip() or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"`{command}` did not return JSON: {text[:200]!r}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"`{command}` returned {type(data).__name__}, not an object")
    return data


def parse_bgp_sessions(text: str) -> tuple[BgpSession, ...]:
    """`show bgp summary json` → every peer of every address family, once each."""
    sessions: dict[str, BgpSession] = {}
    for family in _json(text, BGP_SUMMARY_COMMAND).values():
        peers = family.get("peers", {}) if isinstance(family, dict) else {}
        for peer, info in peers.items():
            if peer not in sessions and isinstance(info, dict):
                sessions[peer] = BgpSession(peer=peer, state=str(info.get("state", "")))
    return tuple(sessions.values())


def route_command(prefix: str) -> str:
    network = ipaddress.ip_network(prefix, strict=False)
    table = "ipv6" if network.version == 6 else "ip"
    return f'vtysh -c "show {table} route {prefix} json"'


def parse_installed_next_hops(text: str) -> int:
    """`show ip route <prefix> json` → next hops in the FIB across its installed routes (0 when absent)."""
    count = 0
    for entries in _json(text, "show ip route <prefix> json").values():
        for entry in entries if isinstance(entries, list) else []:
            if entry.get("installed"):
                count += sum(1 for hop in entry.get("nexthops", []) if hop.get("fib"))
    return count


def routing_summary(session: NodeSession, prefixes: list[str]) -> RoutingSummary:
    for prefix in prefixes:
        try:
            ipaddress.ip_network(prefix, strict=False)
        except ValueError as exc:
            raise ValueError(f"not a prefix: {prefix!r}") from exc
    sessions = parse_bgp_sessions(run(session, BGP_SUMMARY_COMMAND))
    installed = {p: parse_installed_next_hops(run(session, route_command(p))) for p in prefixes}
    return RoutingSummary(sessions=sessions, installed_next_hops=installed)


def parse_maximum_paths(text: str) -> int | None:
    """`maximum-paths N` under the default VRF's `router bgp` IPv4 unicast family; None when absent.

    FRR prints the line only when it differs from bgpd's default, so absent
    does not mean 1 (see `ecmp_width`).
    """
    in_bgp = in_family = False
    for raw in text.splitlines():
        line = raw.strip()
        if re.fullmatch(r"router bgp \d+", line):
            in_bgp = True
        elif in_bgp and line == "address-family ipv4 unicast":
            in_family = True
        elif in_family and line == "exit-address-family":
            in_family = False
        elif in_bgp and raw.rstrip() == "exit":
            in_bgp = False
        elif in_family:
            match = re.fullmatch(r"maximum-paths (\d+)", line)
            if match:
                return int(match.group(1))
    return None


def parse_zebra_ecmp_maximum(text: str) -> int:
    """`show zebra`'s `ECMP Maximum` row: the most next hops FRR installs per route."""
    match = re.search(r"^\s*ECMP Maximum\s+(\d+)\s*$", text, re.MULTILINE)
    if match is None:
        raise ValueError(f"`{ZEBRA_COMMAND}` has no ECMP Maximum row: {text[:200]!r}")
    return int(match.group(1))


def ecmp_width(session: NodeSession) -> int:
    """The configured `maximum-paths`, else bgpd's default: FRR's multipath limit.

    FRR omits `maximum-paths` from the running config when it equals bgpd's
    default, which is the multipath limit FRR was built with (SONiC starts
    bgpd without `--ecmp`). zebra reports that limit as `ECMP Maximum`.
    """
    configured = parse_maximum_paths(run(session, RUNNING_CONFIG_COMMAND))
    if configured is not None:
        return configured
    return parse_zebra_ecmp_maximum(run(session, ZEBRA_COMMAND))


# --- port MTU ---------------------------------------------------------------------


def parse_port_mtus(text: str, ports: list[str]) -> list[PortMtu]:
    """`sonic-cfggen -d --var-json PORT` → each port's mtu as the IP MTU, the frame 14 bytes larger.

    A port whose PORT entry has no `mtu` raises ValueError: SONiC applies no
    default when the field is removed, the port keeps whatever MTU it last
    had, so the table no longer says what the port carries.
    """
    table = _json(text, PORT_TABLE_COMMAND)
    found: dict[str, PortMtu] = {}
    for port, attrs in table.items():
        mtu = attrs.get("mtu") if isinstance(attrs, dict) else None
        if mtu is None:
            continue
        found[port] = PortMtu(port=port, ip_mtu=int(mtu), max_frame=int(mtu) + _FRAME_OVERHEAD)
    unset = [p for p in ports if p in table and p not in found]
    if unset:
        raise ValueError(f"the PORT table has no mtu for {', '.join(unset)}")
    return _pick(found, ports, "the PORT table")


def port_mtus(session: NodeSession, ports: list[str]) -> list[PortMtu]:
    return parse_port_mtus(run(session, PORT_TABLE_COMMAND), ports)


# --- NTP --------------------------------------------------------------------------


def parse_ntpq_peers(text: str) -> NtpStatus:
    """`ntpq -pn` → synced when the `*` (selected) peer has stratum below 16; offset column in ms."""
    for line in text.splitlines():
        if line.startswith("*"):
            fields = line[1:].split()
            try:
                stratum, offset = int(fields[2]), float(fields[8])
            except (IndexError, ValueError) as exc:
                raise ValueError(f"`{NTPQ_COMMAND}`: cannot read peer line {line!r}") from exc
            if stratum < 16:
                return NtpStatus(synced=True, offset_ms=offset)
    return NtpStatus(synced=False, offset_ms=None)


def parse_chronyc_tracking(text: str) -> NtpStatus:
    """`chronyc tracking` → synced unless `Leap status` is `Not synchronised`.

    A synced node's own stratum is its source's plus one, so it lies in
    1..16 (source below 16). The offset is the `System time` line, positive
    when the clock is fast. A missing or unreadable `Leap status`,
    `Stratum` or `System time` line raises ValueError, as does a synced
    report whose stratum is outside 1..16.
    """
    fields = {
        key.strip(): value.strip()
        for key, sep, value in (line.partition(":") for line in text.splitlines())
        if sep
    }
    for needed in ("Leap status", "Stratum", "System time"):
        if needed not in fields:
            raise ValueError(f"`{CHRONYC_COMMAND}` has no {needed!r} line: {text[:200]!r}")
    if fields["Leap status"] == "Not synchronised":
        return NtpStatus(synced=False, offset_ms=None)
    system = re.fullmatch(r"([-+]?[\d.]+) seconds (fast|slow) of NTP time", fields["System time"])
    if not fields["Stratum"].isdigit() or system is None:
        raise ValueError(f"`{CHRONYC_COMMAND}`: cannot read Stratum/System time: {text[:200]!r}")
    if not 1 <= int(fields["Stratum"]) <= 16:
        raise ValueError(f"`{CHRONYC_COMMAND}`: synced with stratum {fields['Stratum']}")
    seconds = float(system.group(1)) * (1 if system.group(2) == "fast" else -1)
    return NtpStatus(synced=True, offset_ms=seconds * 1000)


def _command_absent(result: subprocess.CompletedProcess) -> bool:
    return result.returncode == 127 or "command not found" in (result.stderr or "")


def ntp_synced(session: NodeSession) -> NtpStatus:
    """`ntpq -pn` where ntpd runs; `chronyc tracking` on images that ship chrony instead."""
    result = require_ssh(session).execute_single(NTPQ_COMMAND)
    if not _command_absent(result):
        if result.returncode != 0:
            raise RuntimeError(
                f"`{NTPQ_COMMAND}` exited {result.returncode}: {(result.stderr or '').strip()}"
            )
        return parse_ntpq_peers(str(result.stdout or ""))
    return parse_chronyc_tracking(run(session, CHRONYC_COMMAND))
