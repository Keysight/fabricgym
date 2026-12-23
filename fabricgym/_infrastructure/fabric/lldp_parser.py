"""Shared parser for ``lldpd``'s JSON neighbor output.

Both SONiC and Linux NOS adapters run the same ``lldpd`` daemon and produce
identical ``lldpctl -f json`` output. The parsing logic is non-trivial (handles
list-of-single-key-dicts and dict-of-ifname-keys layouts that lldpd has used
across versions), so it lives in one place and every driver calls it.
"""

from __future__ import annotations

import json

import structlog

from fabricgym._infrastructure.fabric.nos_adapter import PeerInfo

logger = structlog.get_logger(__name__)


def parse_lldpctl_json(raw: str) -> dict[str, PeerInfo]:
    """Parse the output of ``lldpctl -f json`` into ``{local_iface: PeerInfo}``.

    Returns an empty dict for empty input. Raises ``ValueError`` if the input
    isn't valid JSON. Per-interface entries with missing/non-string port IDs
    are logged and dropped.

    Args:
        raw: Output of ``lldpctl -f json``.

    Returns:
        Each local interface that has a neighbor, mapped to its `PeerInfo`.

    Since: v1.0.0
    """
    raw = raw.strip()
    if not raw:
        return {}
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"lldpctl returned non-JSON output: {exc}") from exc

    ifaces = doc.get("lldp", {}).get("interface", {})
    # Newer lldpd: dict keyed by ifname. Older: list of single-key dicts.
    if isinstance(ifaces, list):
        iter_items: list[tuple[str, object]] = []
        for entry in ifaces:
            if isinstance(entry, dict):
                iter_items.extend(entry.items())
    elif isinstance(ifaces, dict):
        iter_items = list(ifaces.items())
    else:
        return {}

    peers: dict[str, PeerInfo] = {}
    for ifname, ifdata in iter_items:
        if not isinstance(ifdata, dict):
            continue
        chassis = ifdata.get("chassis", {})
        if not isinstance(chassis, dict) or not chassis:
            continue
        # Chassis is keyed by sysname; take the first (and usually only) key.
        sysname_raw, _ = next(iter(chassis.items()))
        sysname = sysname_raw.split(".", 1)[0].lower()
        port = ifdata.get("port", {})
        pid = port.get("id", {})
        if not isinstance(pid, dict):
            continue
        pid_type = str(pid.get("type", "")).lower()
        pid_value = pid.get("value")
        if not isinstance(pid_value, str) or not pid_value:
            logger.warning(
                "lldp_missing_port_id_value",
                local_iface=ifname,
                peer=sysname,
                raw_value=pid_value,
            )
            continue
        peers[ifname] = PeerInfo(
            sysname=sysname,
            port_id=pid_value,
            port_id_subtype=pid_type,
            port_description=port.get("descr") if isinstance(port.get("descr"), str) else None,
        )
    return peers
