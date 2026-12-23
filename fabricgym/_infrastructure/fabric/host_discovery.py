"""Per-host NIC + VRF probe used by `fabric discover` for shared-host fabrics.

Builds the per-NIC VRF mapping (`vrf_per_interface`) by ssh'ing to the host
and running a single `ip -j link show`. Under VRF enslavement, each fabric
NIC's `master` field points at its VRF master device (typically
`vrf-fabN`); non-VRF'd NICs have no master and are skipped.

Unlike `cable_discovery.py` which probes inter-switch LLDP, this module
covers the host side of shared-host fabric labs.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fabricgym._infrastructure.fabric.managed_ssh import ManagedSSHExecutor

_VRF_MASTER_PREFIX = "vrf-"
_NON_FABRIC_IFACES = frozenset({"lo"})


def probe_host_vrfs(executor: ManagedSSHExecutor) -> dict[str, str]:
    """Probe a host's default ns for its per-NIC VRF mapping.

    Returns a dict ``{nic_name: vrf_name}`` for every NIC whose
    `master` field is a VRF (name starts with ``vrf-``). NICs with
    no VRF master, and the loopback, are excluded. The executor must
    be unwrapped (no isolation context); the probe runs in default ns
    because VRF enslavement keeps NICs visible there.
    """
    result = executor.execute_single("ip -j -d link show")
    raw = str(result.stdout or "").strip()
    if not raw:
        return {}
    parsed = json.loads(raw)
    vrf_map: dict[str, str] = {}
    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        ifname = entry.get("ifname")
        master = entry.get("master")
        if not isinstance(ifname, str) or ifname in _NON_FABRIC_IFACES:
            continue
        if isinstance(master, str) and master.startswith(_VRF_MASTER_PREFIX):
            vrf_map[ifname] = master
    return vrf_map


def probe_host_interface_l3(
    executor: ManagedSSHExecutor,
    *,
    iface: str,
) -> tuple[str, int] | None:
    """Read the first IPv4 (ip, prefix_len) on a host's NIC.

    Probes the default namespace. Under VRF enslavement, NICs remain
    visible in the default namespace, so a single `ip addr show` covers
    both VRF'd and non-VRF'd interfaces. Returns None when the NIC has
    no IPv4 address. For multi-interface callers, prefer
    :func:`probe_host_all_interface_l3` -- it bundles the lookup into a
    single SSH session.
    """
    return probe_host_all_interface_l3(executor).get(iface)


def probe_host_all_interface_l3(
    executor: ManagedSSHExecutor,
) -> dict[str, tuple[str, int]]:
    """One ``ip -j -4 addr show`` fetch → ``{ifname: (ip, prefix_len)}``.

    Same semantics as :func:`probe_host_interface_l3`, but the whole host's
    address table comes back in one round-trip so iteration over many NICs
    doesn't pay N × SSH session setup (commonly several seconds per session
    against switches/hosts with slow login shells).
    """
    result = executor.execute_single("ip -j -4 addr show")
    raw = (result.stdout or "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, list):
        return {}
    out: dict[str, tuple[str, int]] = {}
    for entry in parsed:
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
            prefix = addr.get("prefixlen")
            if isinstance(local, str) and isinstance(prefix, int):
                out[ifname] = (local, prefix)
                break
    return out
