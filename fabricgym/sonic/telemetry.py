"""SONiC's gNMI telemetry: its profile and its collector-config builder.

The builder subscribes to per-port and per-queue COUNTERS_DB OIDs, resolved
per switch from COUNTERS_PORT_NAME_MAP and COUNTERS_QUEUE_NAME_MAP with a
``gnmic get``, and renames the SAI counters onto core's ``fabricgym_*``
vocabulary (``fabricgym.telemetry.METRIC_NAMES``) with gnmic event
processors. Core's gNMI collector calls it through ``GNMI_PROFILE.build``
with a ``GnmiBuildContext`` for connections, TLS, credentials, stream mode and
the Prometheus output.
"""

from __future__ import annotations

import json
import subprocess
import time
from typing import Any

import structlog

from fabricgym.fabric import DeployedNode
from fabricgym.telemetry import GnmiBuildContext, GnmiProfile

logger = structlog.get_logger(__name__)


class SonicOidResolutionError(Exception):
    """Failed to resolve port-name → SAI OID map from a SONiC switch's COUNTERS_DB."""


# Seconds between retries of the first gNMI Get on a kind whose profile
# lists a startup wait (``GnmiProfile.startup_wait_s``).
GNMI_STARTUP_RETRY_S = 10

# The sample interval below applies only when telemetry.gnmi_stream_mode is
# "sample"; the default, "on-change", has no interval (see
# GnmiBuildContext.stream_mode).
#
# Physical SONiC enforces a separate, lower floor on COUNTERS_DB:
# `InvalidArgument: invalid interval: 100ms. It cannot be less than 1s`.
# This is 30× finer than the OpenConfig floor, so the queue/PFC/buffer
# subscriptions (all on COUNTERS_DB) should run at 1s rather than 30s —
# yielding 1s-window per-poll-window peaks on the watermark counters
# instead of 30s-window. Sub-second is rejected server-side.
# Verified 2026-11-02 on a SONiC ec202211 build: its COUNTERS_DB sample stream
# repeated a queue's values for minutes while the database changed them every
# 200 ms, and the on-change stream matched the database exactly.
SONIC_COUNTERS_DB_INTERVAL_S = 1

# SAI counter name regex → (new metric name, {label_name: capture_group_name})
# Used to build gnmic event-processors that rename SAI counters from the
# COUNTERS_DB subscribe stream to fabricgym-namespaced metric names with
# priority labels extracted from the original counter name.
#
# Every new name is one of core's METRIC_NAMES, the only names reports and
# the Parquet export read. Unmapped SAI counters are still emitted to
# Prometheus with their raw names but won't reach parquet.
_SAI_TO_OPENCONFIG_RENAMES: dict[str, tuple[str, dict[str, str]]] = {
    r"^SAI_PORT_STAT_PFC_(?P<priority>[0-7])_RX_PKTS$": (
        "fabricgym_pfc_in_priority_pkts",
        {"priority": "priority"},
    ),
    r"^SAI_PORT_STAT_PFC_(?P<priority>[0-7])_TX_PKTS$": (
        "fabricgym_pfc_out_priority_pkts",
        {"priority": "priority"},
    ),
    # Per-port interface SAI counters. Sourced from COUNTERS_DB at the
    # 1s gNMI floor (vs. 30s on OC-YANG /state/counters), with the
    # add-iface-* processors translating the OID back into the
    # `interface` tag. Names match the canonical OC-YANG names that
    # downstream viz code (data.py, freshness, etc.) already expects.
    r"^SAI_PORT_STAT_IF_IN_OCTETS$": ("fabricgym_iface_in_octets", {}),
    r"^SAI_PORT_STAT_IF_OUT_OCTETS$": ("fabricgym_iface_out_octets", {}),
    r"^SAI_PORT_STAT_IF_IN_UCAST_PKTS$": ("fabricgym_iface_in_unicast_pkts", {}),
    r"^SAI_PORT_STAT_IF_OUT_UCAST_PKTS$": ("fabricgym_iface_out_unicast_pkts", {}),
    r"^SAI_PORT_STAT_IF_IN_MULTICAST_PKTS$": ("fabricgym_iface_in_multicast_pkts", {}),
    r"^SAI_PORT_STAT_IF_OUT_MULTICAST_PKTS$": ("fabricgym_iface_out_multicast_pkts", {}),
    r"^SAI_PORT_STAT_IF_IN_BROADCAST_PKTS$": ("fabricgym_iface_in_broadcast_pkts", {}),
    r"^SAI_PORT_STAT_IF_OUT_BROADCAST_PKTS$": ("fabricgym_iface_out_broadcast_pkts", {}),
    r"^SAI_PORT_STAT_IF_IN_ERRORS$": ("fabricgym_iface_in_errors", {}),
    r"^SAI_PORT_STAT_IF_OUT_ERRORS$": ("fabricgym_iface_out_errors", {}),
    r"^SAI_PORT_STAT_IF_IN_DISCARDS$": ("fabricgym_iface_in_discards", {}),
    r"^SAI_PORT_STAT_IF_OUT_DISCARDS$": ("fabricgym_iface_out_discards", {}),
    # MAC pause frame counters — same data as OC-YANG's ethernet
    # in/out-mac-pause-frames, but available from COUNTERS_DB at 1s.
    # (Bonus: a production SONiC 202012 build doesn't expose mac-pause
    # via OC-YANG at all, so this is the only path that works there.)
    r"^SAI_PORT_STAT_PAUSE_RX_PKTS$": ("fabricgym_iface_in_mac_pause_frames", {}),
    r"^SAI_PORT_STAT_PAUSE_TX_PKTS$": ("fabricgym_iface_out_mac_pause_frames", {}),
    # Per-queue SAI counters. The queue index is not in the counter name —
    # it comes from COUNTERS_QUEUE_NAME_MAP (Ethernet0:N → oid) and is
    # injected as the `queue` tag by the add-queue-* processors. The OID
    # is still extracted from the value-key by the shared SAI extract
    # pipeline.
    #
    # The three buffer-occupancy counters stay separate metrics because
    # platforms differ in which they populate: one SONiC build reports the
    # shared-buffer watermark, another only the whole-queue watermark plus
    # the current occupancy. The report decides which to chart; the
    # collector never substitutes one for another.
    r"^SAI_QUEUE_STAT_SHARED_WATERMARK_BYTES$": (
        "fabricgym_queue_shared_watermark_bytes",
        {},
    ),
    r"^SAI_QUEUE_STAT_WATERMARK_BYTES$": ("fabricgym_queue_watermark_bytes", {}),
    r"^SAI_QUEUE_STAT_CURR_OCCUPANCY_BYTES$": ("fabricgym_queue_current_occupancy_bytes", {}),
    r"^SAI_QUEUE_STAT_BYTES$": ("fabricgym_queue_out_bytes", {}),
    r"^SAI_QUEUE_STAT_PACKETS$": ("fabricgym_queue_out_pkts", {}),
    r"^SAI_QUEUE_STAT_DROPPED_BYTES$": ("fabricgym_queue_dropped_bytes", {}),
    r"^SAI_QUEUE_STAT_DROPPED_PACKETS$": ("fabricgym_queue_dropped_pkts", {}),
    r"^SAI_QUEUE_STAT_WRED_ECN_MARKED_BYTES$": ("fabricgym_queue_ecn_marked_bytes", {}),
    r"^SAI_QUEUE_STAT_WRED_ECN_MARKED_PACKETS$": ("fabricgym_queue_ecn_marked_pkts", {}),
}


def _resolve_port_oids(
    device: DeployedNode,
    credentials: tuple[str, str],
    ctx: GnmiBuildContext,
) -> dict[str, str]:
    """Resolve port-name -> SAI OID map via gnmic Get on COUNTERS_PORT_NAME_MAP.

    Raises SonicOidResolutionError on any failure (transport, auth, empty
    response). Caller is expected to abort config-gen for this device.
    """
    username, password = credentials
    address, tls_flags = ctx.resolve_connection(device)
    cmd = [
        "gnmic",
        "-a",
        address,
        *tls_flags,
        "-u",
        username,
        "-p",
        password,
        "--timeout",
        "10s",
        "get",
        "--target",
        "COUNTERS_DB",
        "--path",
        "COUNTERS_PORT_NAME_MAP",
        "--encoding",
        "json_ietf",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    if result.returncode != 0:
        raise SonicOidResolutionError(
            f"gnmic get COUNTERS_PORT_NAME_MAP failed for {device.name} "
            f"({device.control_address}): {result.stderr.strip()}"
        )
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as e:
        raise SonicOidResolutionError(
            f"gnmic returned non-JSON output for {device.name} ({device.control_address}): {e}"
        ) from e

    for entry in payload:
        for update in entry.get("updates", []):
            values = update.get("values", {})
            port_map = values.get("COUNTERS_PORT_NAME_MAP", {})
            if isinstance(port_map, dict) and port_map:
                return {str(k): str(v) for k, v in port_map.items()}

    raise SonicOidResolutionError(
        f"No COUNTERS_PORT_NAME_MAP found in gnmic response for "
        f"{device.name} ({device.control_address})"
    )


def _resolve_port_oids_when_up(
    device: DeployedNode,
    credentials: tuple[str, str],
    ctx: GnmiBuildContext,
) -> dict[str, str]:
    """`_resolve_port_oids`, retried for up to the profile's startup wait on a
    kind whose gnmi service starts late; the first Get failing fast elsewhere."""
    wait_s = GNMI_PROFILE.startup_wait_s.get(device.kind, 0)
    deadline = time.monotonic() + wait_s
    while True:
        try:
            return _resolve_port_oids(device, credentials, ctx)
        except SonicOidResolutionError as exc:
            if time.monotonic() >= deadline:
                if wait_s:
                    raise SonicOidResolutionError(
                        f"gNMI on {device.name} ({device.control_address}) did not answer "
                        f"within {wait_s} s; its gnmi service starts minutes after boot "
                        f"and after a config reload. Last error: {exc}"
                    ) from exc
                raise
            logger.info("gnmi_not_up_yet", node=device.name, error=str(exc))
            time.sleep(GNMI_STARTUP_RETRY_S)


def _resolve_queue_oids(
    device: DeployedNode,
    credentials: tuple[str, str],
    ctx: GnmiBuildContext,
) -> dict[str, tuple[str, str]]:
    """Resolve queue OIDs for the device's topology-deployed ports.

    Returns a dict ``{oid: (port_name, queue_index)}``. Keys in
    COUNTERS_QUEUE_NAME_MAP look like ``Ethernet0:5`` (port plus queue
    index). Only entries whose port name appears on the device's
    DeployedInterface list are kept — chassis-wide subscribes (all 3096
    queue OIDs on a 258-port chassis) caused transient COUNTERS_DB
    starvation in lab probing, so we narrow to ports the topology
    actually uses.

    Raises SonicOidResolutionError on transport/auth/empty-response
    failure (same contract as ``_resolve_port_oids``).
    """
    username, password = credentials
    address, tls_flags = ctx.resolve_connection(device)
    cmd = [
        "gnmic",
        "-a",
        address,
        *tls_flags,
        "-u",
        username,
        "-p",
        password,
        "--timeout",
        "10s",
        "get",
        "--target",
        "COUNTERS_DB",
        "--path",
        "COUNTERS_QUEUE_NAME_MAP",
        "--encoding",
        "json_ietf",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    if result.returncode != 0:
        raise SonicOidResolutionError(
            f"gnmic get COUNTERS_QUEUE_NAME_MAP failed for {device.name} "
            f"({device.control_address}): {result.stderr.strip()}"
        )
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as e:
        raise SonicOidResolutionError(
            f"gnmic returned non-JSON output for {device.name} ({device.control_address}): {e}"
        ) from e

    raw: dict[str, str] = {}
    for entry in payload:
        for update in entry.get("updates", []):
            values = update.get("values", {})
            queue_map = values.get("COUNTERS_QUEUE_NAME_MAP", {})
            if isinstance(queue_map, dict) and queue_map:
                raw = {str(k): str(v) for k, v in queue_map.items()}
                break
        if raw:
            break
    if not raw:
        raise SonicOidResolutionError(
            f"No COUNTERS_QUEUE_NAME_MAP found in gnmic response for "
            f"{device.name} ({device.control_address})"
        )

    topology_ports = {iface.name for iface in device.interfaces}
    oid_to_port_q: dict[str, tuple[str, str]] = {}
    for key, oid in raw.items():
        port, sep, queue_idx = key.partition(":")
        if not sep or not queue_idx.isdigit():
            continue
        if port not in topology_ports:
            continue
        oid_to_port_q[oid] = (port, queue_idx)
    return oid_to_port_q


def build_subscribe_config(devices: list[DeployedNode], ctx: GnmiBuildContext) -> dict[str, Any]:
    """Build a gnmic subscribe config for SONiC devices (physical, or VMs).

    Single subscription: counters_db → COUNTERS/oid:0x... per port and
    queue (target=COUNTERS_DB). Per-port interface counters, per-queue
    SAI counters, PFC priority counters and MAC pause counters all
    live in COUNTERS_DB and subscribe at 1s — the server-enforced
    floor on this target — vs. OC-YANG's 30s.

    Event-processors rename SAI counter names from the COUNTERS_DB
    stream into fabricgym-namespaced metrics with priority/queue
    labels. COUNTERS_DB rather than OC-YANG because OC-YANG floors
    sampling at 30s, its openconfig-qos queue paths crash the SONiC
    gNMI server, and some SONiC builds don't expose MAC pause counters
    through OpenConfig at all (see
    docs/site/contributing/design/telemetry.md#why-counters-db).
    """
    targets = {}
    # SAI OIDs typically repeat across SONiC switches in a homogeneous
    # fleet (same OID strings, different per-switch port mappings). gnmic
    # broadcasts the counters_db subscription to every target, so dedup
    # via a set — without it we send the same path N×fleet-size and the
    # 2026-05-05 bisect tied overlong path lists to silent streams.
    all_oids: set[str] = set()
    # device.name → {oid_string: port_name}, used to emit per-(switch, OID)
    # add-tag processors that translate OID back into a human port name.
    device_oid_to_port: dict[str, dict[str, str]] = {}
    # device.name → {oid_string: (port_name, queue_idx)} for queue OIDs.
    # Same role as device_oid_to_port but emits add-tag processors that
    # inject both `interface` and `queue` tags. Filtered to ports the
    # topology declares (see _resolve_queue_oids).
    device_queue_oid_to_port_q: dict[str, dict[str, tuple[str, str]]] = {}
    for device in devices:
        address, _flags = ctx.resolve_connection(device)
        credentials = ctx.credentials(device)
        username, password = credentials
        tls = ctx.tls_fields(device)
        target_cfg: dict[str, object] = {
            "address": address,
            "username": username,
            "password": password,
            "insecure": True,
            "name": device.name,
            "subscriptions": ["counters_db"],
        }
        if tls:
            target_cfg.update(tls)
            # gnmic rejects insecure: true alongside TLS fields.
            target_cfg.pop("insecure", None)
        targets[device.name] = target_cfg
        port_oids = _resolve_port_oids_when_up(device, credentials, ctx)
        all_oids.update(port_oids.values())
        device_oid_to_port[device.name] = {oid: port for port, oid in port_oids.items()}

        queue_oid_to_port_q = _resolve_queue_oids(device, credentials, ctx)
        all_oids.update(queue_oid_to_port_q.keys())
        device_queue_oid_to_port_q[device.name] = queue_oid_to_port_q
    all_oid_paths = [f"COUNTERS/{oid}" for oid in sorted(all_oids)]

    cdb_interval_s = SONIC_COUNTERS_DB_INTERVAL_S

    # Inside a gnmic event the value-keys are the *path-form* names (with
    # `/` and `:`, e.g. `/COUNTERS/oid:0x.../SAI_PORT_STAT_PFC_0_RX_PKTS`).
    # The Prometheus output flattens those to `_` separators only AFTER
    # processors run, so the processor regex must match the path form.
    # Pipeline order:
    #   1. sai-extract-{idx}  — pull priority + oid from value-key into tags
    #   2. add-iface-...      — translate (source, oid) → interface tag
    #   3. sai-rename-{idx}   — rename value-key to fabricgym_pfc_*
    # Add-iface must run before rename or the value-key no longer carries
    # the OID for matching.
    processors: dict = {}
    extract_names: list[str] = []
    rename_names: list[str] = []
    for idx, (pattern, (new_name, _labels)) in enumerate(_SAI_TO_OPENCONFIG_RENAMES.items()):
        inner = pattern.removeprefix("^").removesuffix("$")
        wrapped = f"^/COUNTERS/oid:(?P<oid>0x[0-9a-f]+)/{inner}$"
        extract_name = f"sai-extract-{idx}"
        rename_name = f"sai-rename-{idx}"
        processors[extract_name] = {
            "event-extract-tags": {
                "value-names": [wrapped],
                "overwrite": True,
            }
        }
        processors[rename_name] = {
            "event-strings": {
                "value-names": [wrapped],
                "transforms": [
                    {
                        "replace": {
                            "apply-on": "name",
                            "old": wrapped,
                            "new": new_name,
                        }
                    }
                ],
            }
        }
        extract_names.append(extract_name)
        rename_names.append(rename_name)

    # OID→port-name translation. Conditioning on (source, oid) — both set
    # by the upstream sai-extract-* processor — ensures exactly one
    # add-iface processor matches per event, sidestepping the gnmic 0.45
    # value-names multi-match race that previously made every OID's events
    # get tagged with the alphabetically-last port's interface label. The
    # oid tag carries the BARE hex value (no "oid:" prefix) because
    # event-extract-tags's named group captures only the hex characters.
    # See docs/site/contributing/design/telemetry.md#pfc-attribution-invariants, Defect 1.
    add_iface_names: list[str] = []
    for device_name, oid_to_port in sorted(device_oid_to_port.items()):
        for oid, port_name in sorted(oid_to_port.items()):
            # gnmic lowercases processor names internally but case-
            # sensitively matches them against the event-processors list;
            # mixing cases makes "processor not found" at startup.
            proc_name = f"add-iface-{device_name}-{port_name}".lower()
            oid_bare = oid.removeprefix("oid:")
            processors[proc_name] = {
                "event-add-tag": {
                    "condition": (
                        f'(.tags.source == "{device_name}") and (.tags.oid == "{oid_bare}")'
                    ),
                    "overwrite": True,
                    "add": {"interface": port_name},
                }
            }
            add_iface_names.append(proc_name)

    # Same (source, oid) condition pattern as add-iface above, but for
    # queue OIDs — also injects the `queue` tag. The queue index lives in
    # COUNTERS_QUEUE_NAME_MAP's key (Ethernet0:N), not in the SAI counter
    # name, so it has to be carried via add-tag like this rather than
    # extracted from the regex.
    add_queue_names: list[str] = []
    for device_name, oid_to_port_q in sorted(device_queue_oid_to_port_q.items()):
        for oid, (port_name, queue_idx) in sorted(oid_to_port_q.items()):
            proc_name = f"add-queue-{device_name}-{port_name}-{queue_idx}".lower()
            oid_bare = oid.removeprefix("oid:")
            processors[proc_name] = {
                "event-add-tag": {
                    "condition": (
                        f'(.tags.source == "{device_name}") and (.tags.oid == "{oid_bare}")'
                    ),
                    "overwrite": True,
                    "add": {"interface": port_name, "queue": queue_idx},
                }
            }
            add_queue_names.append(proc_name)

    processor_names = extract_names + add_iface_names + add_queue_names + rename_names

    return {
        "targets": targets,
        "subscriptions": {
            "counters_db": {
                "paths": all_oid_paths,
                "target": "COUNTERS_DB",
                **ctx.stream_mode(cdb_interval_s),
            },
        },
        "processors": processors,
        "outputs": ctx.outputs(processor_names),
    }


# gNMI on 8080 for both kinds. Physical SONiC partitions its data into named
# prefix targets and rejects a Subscribe without one; on its OpenConfig paths
# (target OC-YANG) it enforces a 30 s minimum sample interval, and its
# openconfig-qos paths leave the stream silent and then take the gNMI server
# down, so the builder above subscribes to per-port and per-queue COUNTERS_DB
# OIDs instead (docs/site/contributing/design/telemetry.md#why-counters-db).
# The VM (verified on SONiC.202511) answers COUNTERS_DB without TLS but stays
# silent on OpenConfig, and its gnmi service starts minutes after boot and
# after a config reload.
GNMI_PROFILE = GnmiProfile(
    label="SONiC",
    port=8080,
    default_credentials={"sonic-vm": ("admin", "admin")},
    prefix_target="OC-YANG",
    prefix_targets=frozenset({"OC-YANG", "COUNTERS_DB", "STATE_DB", "CONFIG_DB"}),
    min_sample_interval_s=30,
    startup_wait_s={"sonic-vm": 600},
    supports_mtls=True,
    build=build_subscribe_config,
)
"""SONiC's gNMI telemetry profile, carried by ``NOS_DEFINITION``."""
