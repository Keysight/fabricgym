"""SONiC RoCEv2 lossless QoS profile generator.

This module is the sole source of truth for RoCEv2 lossless QoS overlay logic.
It is consumed by the physical deployer's convergence path, not run as a
standalone script.

Why a generator instead of a `.conf.tmpl`: SONiC QoS is config_db state, not
CLI lines, and applying it correctly is *procedural* — see the three SONiC
gotchas below — so the string-substitution template renderer can't express it.

SONiC gotchas this profile handles (learned the hard way on Arista 7060X6):
  1. Many platform ``buffers.json.j2`` templates are **lossy-only** (e.g. the
     7060X6 C256S2 SKU). ``config qos reload`` then reproduces a lossy config
     with no lossless pool/profile/PG — PFC is "enabled" but has no headroom.
     This profile builds the lossless buffer model explicitly.
  2. ``BUFFER_QUEUE`` ships as a single range key per port (``|0-9``). You
     cannot merge a lossless ``|3-4`` on top — it overlaps and SAI rejects it.
     The old range key must be DELETED, then split into lossy/lossless/lossy.
  3. This overlay is **runtime state**. Any ``config reload`` or
     ``config qos reload`` wipes it. Re-run ``fabricgym fabric deploy``
     to reapply.
"""

from __future__ import annotations

from fabricgym.fabric import DesiredQos

# --- RoCEv2 QoS design constants (speed-independent) ------------------------
# DSCP->TC uses the stock AZURE map already present in base config_db; RoCEv2
# data lands on TC/queue 3, CNP on 4 (DSCP 3/4 -> TC 3/4 in the AZURE map).
LOSSLESS_QUEUES = (3, 4)  # PFC-protected priorities / queues
PFC_ENABLE = "3,4"

# ECN/WRED marking for DCQCN: mark from 128 KB to 256 KB queue depth at 5% max.
_WRED = {
    "ecn": "ecn_all",
    "green_min_threshold": "131072",
    "green_max_threshold": "262144",
    "green_drop_probability": "5",
    "yellow_min_threshold": "131072",
    "yellow_max_threshold": "262144",
    "yellow_drop_probability": "5",
    "red_min_threshold": "131072",
    "red_max_threshold": "262144",
    "red_drop_probability": "5",
    "wred_green_enable": "true",
    "wred_yellow_enable": "true",
    "wred_red_enable": "true",
}

# DWRR bandwidth weights per queue. Q6 dominant, Q3 (RoCE data) 2x baseline.
_SCHED_WEIGHTS = {"DEFAULT": "10", "Q1": "10", "Q3": "20", "Q4": "10", "Q6": "70"}
_QUEUE_SCHED = {
    0: "DEFAULT",
    1: "Q1",
    2: "DEFAULT",
    3: "Q3",
    4: "Q4",
    5: "DEFAULT",
    6: "Q6",
    7: "DEFAULT",
    8: "DEFAULT",
    9: "DEFAULT",
}
NUM_QUEUES = 10

# --- Per-speed PFC headroom (Broadcom TH5 / Arista 7060X6-64PE) --------------
# size/xon/xoff/xon_offset for the ingress lossless (pg_lossless) profile.
# 100G & 200G: from the platform's 256x200G pg_profile_lookup.ini (5m and 40m
#   rows are identical). 400G: from the lab's prior 400G WRED config — the
#   64x400G SKU ships an empty lookup, so treat this as empirical, not vendor.
# Extend from /usr/share/sonic/device/<platform>/<hwsku>/pg_profile_lookup.ini.
HEADROOM = {
    100000: {
        "size": "18796",
        "xon": "0",
        "xoff": "300990",
        "xon_offset": "3556",
        "dynamic_th": "0",
    },
    200000: {
        "size": "18796",
        "xon": "0",
        "xoff": "300990",
        "xon_offset": "3556",
        "dynamic_th": "0",
    },
    400000: {
        "size": "18796",
        "xon": "0",
        "xoff": "612140",
        "xon_offset": "3556",
        "dynamic_th": "0",
    },
}

# Ingress shared-headroom pool reservation. Must cover
# len(ports) * len(LOSSLESS_QUEUES) * profile.xoff with margin.
DEFAULT_POOL_XOFF = "29423360"
INGRESS_POOL = "ingress_lossy_pool"  # base pools are named *_lossy_pool
EGRESS_POOL = "egress_lossy_pool"


def build_overlay(
    ports: list[str],
    speed: int,
    *,
    pool_xoff: str = DEFAULT_POOL_XOFF,
    ingress_pool: str = INGRESS_POOL,
    egress_pool: str = EGRESS_POOL,
) -> dict:
    """Return the config_db overlay dict for RoCEv2 lossless on `ports` at `speed`.

    Args:
        ports: List of interface names (e.g., ["Ethernet0", "Ethernet4"]).
        speed: SONiC PORT.speed convention (Mbps-denominated: 100000 = 100G port,
            200000 = 200G, 400000 = 400G).
        pool_xoff: Ingress shared-headroom reservation (bytes).
        ingress_pool: Ingress pool name.
        egress_pool: Egress pool name.

    Returns:
        config_db overlay as nested dict: {"TABLE": {"key": fields}}.
    """
    if speed not in HEADROOM:
        raise ValueError(
            f"no headroom values for speed {speed}; known: {sorted(HEADROOM)}. "
            f"Add a row from the platform pg_profile_lookup.ini."
        )
    hr = HEADROOM[speed]
    pg_profile = f"pg_lossless_{speed}_profile"

    overlay: dict = {
        "BUFFER_POOL": {
            ingress_pool: {
                "mode": "dynamic",
                "type": "ingress",
                "size": "166115492",
                "xoff": pool_xoff,
            },
        },
        "BUFFER_PROFILE": {
            pg_profile: {"pool": ingress_pool, **hr},
            "egress_lossless_profile": {"pool": egress_pool, "size": "0", "static_th": "167546528"},
        },
        "WRED_PROFILE": {f"WRED_LOSSLESS_Q{q}": dict(_WRED) for q in LOSSLESS_QUEUES},
        "SCHEDULER": {
            f"SCHEDULER_{k}": {"type": "DWRR", "weight": w} for k, w in _SCHED_WEIGHTS.items()
        },
        "BUFFER_PG": {},
        "BUFFER_QUEUE": {},
        "QUEUE": {},
        "PORT_QOS_MAP": {},
    }
    lo, hi = min(LOSSLESS_QUEUES), max(LOSSLESS_QUEUES)  # contiguous 3-4
    for p in ports:
        overlay["PORT_QOS_MAP"][p] = {
            "dscp_to_tc_map": "AZURE",
            "tc_to_queue_map": "AZURE",
            "tc_to_pg_map": "AZURE",
            "pfc_to_queue_map": "AZURE",
            "pfc_enable": PFC_ENABLE,
            "pfcwd_sw_enable": PFC_ENABLE,
        }
        overlay["BUFFER_PG"][f"{p}|{lo}-{hi}"] = {"profile": pg_profile}
        # split the single |0-(N-1) lossy range into lossy / lossless / lossy
        overlay["BUFFER_QUEUE"][f"{p}|0-{lo - 1}"] = {"profile": "egress_lossy_profile"}
        overlay["BUFFER_QUEUE"][f"{p}|{lo}-{hi}"] = {"profile": "egress_lossless_profile"}
        overlay["BUFFER_QUEUE"][f"{p}|{hi + 1}-{NUM_QUEUES - 1}"] = {
            "profile": "egress_lossy_profile"
        }
        for q in range(NUM_QUEUES):
            entry = {"scheduler": f"SCHEDULER_{_QUEUE_SCHED[q]}"}
            if q in LOSSLESS_QUEUES:
                entry["wred_profile"] = f"WRED_LOSSLESS_Q{q}"
            overlay["QUEUE"][f"{p}|{q}"] = entry
    return overlay


def flatten_overlay(overlay: dict) -> dict[str, dict]:
    """Convert nested overlay to flat key format.

    {"TABLE": {"key": fields}} -> {"TABLE|key": fields} for the diff engine.
    """
    flat: dict[str, dict] = {}
    for table, entries in overlay.items():
        for key, fields in entries.items():
            flat[f"{table}|{key}"] = fields
    return flat


def pre_delete_keys(ports: list[str]) -> list[str]:
    """Full-range BUFFER_QUEUE keys that must be DELeted before applying the overlay.

    SAI rejects overlapping queue ranges — script gotcha #2.
    """
    return [f"BUFFER_QUEUE|{p}|0-{NUM_QUEUES - 1}" for p in ports]


def overlay_for(qos: DesiredQos) -> dict:
    """Dispatch on QoS profile to generate the overlay.

    Args:
        qos: Desired QoS configuration with profile, ports, and speed_mbps.

    Returns:
        config_db overlay.

    Raises:
        ValueError: If profile is unknown.
    """
    if qos.profile != "roce-lossless":
        raise ValueError(f"unknown qos profile {qos.profile!r}; known: ['roce-lossless']")
    return build_overlay(qos.ports, qos.speed_mbps)
