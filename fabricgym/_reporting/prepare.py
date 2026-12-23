"""Typed per-run data preparation beneath the report sources.

Each prepare_* function takes a RunDataLoader (or list thereof) and returns
a typed dataclass ready for Plotly rendering, or None when required data is
missing. The canonical tables in ``tables.py`` build on these. All heavy
lifting (rate computation, alignment, filtering) is delegated to the
transforms module so that this layer stays declarative.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
import structlog

from fabricgym._reporting.buffer_counters import (
    BUFFER_OCCUPANCY_NOISE_FLOOR_BYTES,
    PFC_METRIC_PATTERNS,
    SHARED_WATERMARK_COUNTER,
    QueueBufferCounter,
    _queue_counter_rows,
    queue_counter_peak,
)
from fabricgym._reporting.data.freshness import (
    compute_target_health_gaps,
    is_unmonitored,
    unrecorded_nodes,
)
from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.data.transforms import (
    bytes_to_gbps,
    compute_rate,
    filter_fabric_interfaces,
    ms_to_datetime,
)

logger = structlog.get_logger(__name__)

# ===================================================================
# Single-run dataclasses
# ===================================================================


@dataclass
class SummaryTableData:
    """Multi-fabric comparison summary table rows."""

    rows: list[dict]


@dataclass
class IngressUtilizationData:
    """Per-host-facing-port ingress utilization over time."""

    df: pd.DataFrame  # columns: timestamp_dt, interface, rate_gbps
    title: str = ""
    y_label: str = "Ingress Rate (Gbps)"


@dataclass
class UplinkUtilizationData:
    """Aggregate leaf→spine uplink utilization over time."""

    df: pd.DataFrame  # columns: timestamp_dt, rate_gbps
    title: str = ""
    y_label: str = "Aggregate Uplink Rate (Gbps)"


@dataclass
class PFCStatisticsData:
    """PFC pause frame counts by tier.

    `pause_frames` is the per-tier total (sum across all PFC metrics) and
    keeps the existing single-bar-per-tier behaviour for runs whose
    timeseries don't carry a `priority` label.

    `per_priority` is an optional tier → {priority: count} breakdown,
    populated when the parquet carries the `priority` column (SONiC
    `fabricgym_pfc_*_priority_pkts` counters). When set, the renderer
    stacks the priorities within each tier's bar instead of showing a
    single aggregate, letting the operator see which traffic class
    drove the pause traffic.
    """

    tiers: list[str]
    pause_frames: list[float]
    per_priority: dict[str, dict[str, float]] | None = None
    title: str = ""


@dataclass
class BufferOccupancyData:
    """One per-queue buffer counter over time (Section 4.3).

    `df` holds the per-queue maximum across interfaces at each timestamp;
    `peak_per_queue` and `peak_interface_per_queue` are the run-wide
    summary used by the renderer's headline numbers. Queues that never
    crossed a small threshold are dropped so an idle topology doesn't
    render twelve overlapping zero lines.
    """

    df: pd.DataFrame  # columns: timestamp_dt, queue, bytes
    peak_per_queue: dict[str, float]
    peak_interface_per_queue: dict[str, str]
    title: str = ""


# ===================================================================
# Single-run prepare_* functions
# ===================================================================


# ===================================================================
# Section 4.2: Fabric Health Diagnostics
# ===================================================================


def _interface_label(node: str, interface: str) -> str:
    """Build a display label from node + interface, omitting empty node."""
    if node:
        return f"{node}:{interface}"
    return interface


@dataclass
class _TopologyMap:
    """Parsed topology link information for interface classification and labeling."""

    host_ifaces: list[str]  # SONiC interface names connected to hosts
    uplink_ifaces: list[str]  # SONiC interface names connected to other switches
    # Maps (switch_node, SONiC_iface) -> peer node name
    # e.g. ("leaf1", "Ethernet16") -> "host1"
    peer_map: dict[tuple[str, str], str]
    # Maps switch node name -> set of SONiC interface names on that node
    node_ifaces: dict[str, set[str]]


def _classify_links(
    links: list[dict],
    roles: dict[str, str],
) -> _TopologyMap | None:
    """Classify switch interfaces from a flat link list + per-node role map.

    Each link dict has ``src_node``, ``src_port``, ``dst_node``, ``dst_port``.
    Roles are NodeRole values as strings (``host``, ``leaf``, ``spine``, ...).
    Any non-``host`` role is treated as a switch.
    """
    host_ifaces: set[str] = set()
    uplink_ifaces: set[str] = set()
    peer_map: dict[tuple[str, str], str] = {}
    node_ifaces: dict[str, set[str]] = {}

    for link in links:
        endpoints = (
            (link.get("src_node"), link.get("src_port"), link.get("dst_node")),
            (link.get("dst_node"), link.get("dst_port"), link.get("src_node")),
        )
        for local_node, local_port, peer_node in endpoints:
            if not local_node or not local_port or not peer_node:
                continue
            local_role = roles.get(local_node)
            if local_role is None or local_role == "host":
                continue
            node_ifaces.setdefault(local_node, set()).add(local_port)
            peer_map[(local_node, local_port)] = peer_node
            if roles.get(peer_node) == "host":
                host_ifaces.add(local_port)
            else:
                uplink_ifaces.add(local_port)

    if not host_ifaces and not uplink_ifaces:
        return None

    return _TopologyMap(
        host_ifaces=sorted(host_ifaces),
        uplink_ifaces=sorted(uplink_ifaces),
        peer_map=peer_map,
        node_ifaces=node_ifaces,
    )


def _load_topology_artifact(loader: RunDataLoader) -> _TopologyMap | None:
    """Classify links from the per-run topology.json artifact.

    Returns None when the manifest carries no ``topology_artifact`` pointer or
    the file is missing/unparseable; callers fall back to permissive plotting.
    """
    artifact = loader.topology_artifact()
    if artifact is None:
        return None
    nodes = artifact.get("nodes") or []
    links = artifact.get("links") or []
    roles = {n["name"]: n["role"] for n in nodes if n.get("name") and n.get("role")}
    return _classify_links(links, roles)


def _drop_host_series(ts: pd.DataFrame, loader: RunDataLoader) -> pd.DataFrame:
    """Keep only rows of switch nodes.

    Host kernel counters share the ``fabricgym_iface_*`` names with switch
    ports, so a host's ``eth1`` would match a spine's ``eth1`` by interface
    name alone. Roles come from topology.json; ``node`` may be a control
    address, which the manifest's node_map resolves to the logical name.
    Rows whose node is not a known host stay (degraded labels), as does
    every row when the run has no topology artifact.
    """
    artifact = loader.topology_artifact()
    if artifact is None or "node" not in ts.columns:
        logger.warning(
            "host_series_filter_not_applied",
            reason="no topology artifact" if artifact is None else "no node column",
        )
        return ts
    # NodeRole is {super_spine, spine, leaf, rail, host}: not-host is switch.
    hosts = {
        n["name"] for n in artifact.get("nodes") or [] if n.get("name") and n.get("role") == "host"
    }
    if not hosts:
        return ts
    node_map = loader.manifest().get("topology", {}).get("node_map") or {}
    host_values = hosts | {addr for addr, name in node_map.items() if name in hosts}
    return ts[~ts["node"].isin(host_values)].copy()


def _build_label_map(
    ts_df: pd.DataFrame,
    topo_map: _TopologyMap | None,
    manifest_node_map: dict[str, str] | None = None,
) -> dict[tuple[str, str], str]:
    """Build a (node, interface) -> display_label mapping.

    Uses ``manifest_node_map`` (IP→name from manifest topology.node_map)
    when available.  Falls back to treating node values as names directly
    (future runs where gnmi_exporter emits names).

    Display label format: "node_name→peer_node" (e.g. "leaf1→host1")
    falling back to "node_name:EthernetX" if peer not found.
    """
    label_map: dict[tuple[str, str], str] = {}

    if not topo_map:
        return label_map

    # Build node_value → node_name mapping
    ip_to_name: dict[str, str] = {}
    sample_nodes = [n for n in ts_df["node"].unique() if n]

    if manifest_node_map:
        # Preferred: use the IP→name mapping stored in the manifest
        ip_to_name = dict(manifest_node_map)
    elif sample_nodes and not sample_nodes[0].replace(".", "").isdigit():
        # Node column already has names (future runs with gnmi_exporter fix)
        ip_to_name = {n: n for n in sample_nodes}

    if not ip_to_name:
        return label_map

    # Build labels: use peer node name from topology
    for node_val, node_name in ip_to_name.items():
        ip_interfaces = ts_df[ts_df["node"] == node_val]["interface"].unique()
        for iface in ip_interfaces:
            peer = topo_map.peer_map.get((node_name, iface))
            if peer:
                label_map[(node_val, iface)] = f"{node_name}→{peer}"
            else:
                label_map[(node_val, iface)] = f"{node_name}:{iface}"

    return label_map


def prepare_ingress_utilization(
    loader: RunDataLoader,
) -> IngressUtilizationData | None:
    """Build host-facing port ingress utilization timeseries (Section 4.2.1).

    Uses the containerlab topology YAML to deterministically identify
    host-facing interfaces, then computes per-port ingress rate over time.
    """
    _warn_on_telemetry_gaps("prepare_ingress_utilization", loader)
    ts = loader.timeseries()
    if ts is None or ts.empty:
        logger.warning("prepare_ingress_utilization: no timeseries data")
        return None

    # Filter to ingress (in_octets) metrics
    in_patterns = (
        "gnmi_interface_in_octets",
        "interfaces_interface_state_counters_in_octets",
        # Subscribe-mode canonical name (followup #6).
        "fabricgym_iface_in_octets",
    )
    mask = pd.Series(False, index=ts.index)
    for pattern in in_patterns:
        mask = mask | ts["metric"].str.startswith(pattern, na=False)

    ts_in = ts.loc[mask].copy()
    if ts_in.empty:
        logger.warning("prepare_ingress_utilization: no in_octets metrics")
        return None

    # Exclude management/loopback
    ts_in = filter_fabric_interfaces(ts_in, interface_col="interface")
    ts_in = _drop_host_series(ts_in, loader)
    if ts_in.empty:
        return None

    # Classify interfaces from topology link map (per-run topology.json).
    topo = loader.topology_name()
    topo_map = _load_topology_artifact(loader)
    if topo_map and topo_map.host_ifaces:
        host_ifaces = topo_map.host_ifaces
    else:
        # Fallback: use all active fabric interfaces
        logger.warning("prepare_ingress_utilization: no link map, using all active interfaces")
        active = ts_in.groupby("interface", observed=True)["value"].agg(lambda s: s.max() - s.min())
        host_ifaces = list(active[active > 0].index)

    if not host_ifaces:
        logger.warning("prepare_ingress_utilization: no host-facing interfaces identified")
        return None

    ts_host = ts_in[ts_in["interface"].isin(host_ifaces)].copy()
    if ts_host.empty:
        return None

    manifest_node_map = loader.manifest().get("topology", {}).get("node_map")

    # Build labels first so we can filter to only known fabric links
    label_map = _build_label_map(ts_in, topo_map, manifest_node_map)

    # Filter to rows that map to a known host-facing link (node→host peer)
    if label_map and topo_map:
        # Only keep (node, iface) pairs that are in the peer_map as host-facing
        valid_keys = set()
        for (node_val, iface), _label in label_map.items():
            # Resolve to node name
            node_name = (manifest_node_map or {}).get(node_val, node_val)
            peer = topo_map.peer_map.get((node_name, iface))
            if peer and peer.startswith("host"):
                valid_keys.add((node_val, iface))
        if valid_keys:
            mask = pd.Series(
                [
                    (n, i) in valid_keys
                    for n, i in zip(ts_host["node"], ts_host["interface"], strict=False)
                ],
                index=ts_host.index,
            )
            ts_host = ts_host[mask].copy()
            if ts_host.empty:
                return None

    # Compute rate
    ts_rated = compute_rate(
        ts_host,
        metric_col="metric",
        value_col="value",
        time_col="timestamp",
        group_cols=["node", "interface"],
    )
    if ts_rated.empty:
        return None

    ts_rated["rate_gbps"] = bytes_to_gbps(ts_rated["rate"])
    ts_rated["label"] = [
        label_map.get((n, i), _interface_label(n, i))
        for n, i in zip(ts_rated["node"], ts_rated["interface"], strict=False)
    ]
    ts_rated["timestamp_dt"] = ms_to_datetime(ts_rated["timestamp"])

    result_df = ts_rated[["timestamp_dt", "label", "rate_gbps"]].rename(
        columns={"label": "interface"}
    )

    return IngressUtilizationData(
        df=result_df,
        title=f"Fabric Ingress Utilization — {topo}",
        y_label="Ingress Rate (Gbps)",
    )


def prepare_uplink_utilization(
    loader: RunDataLoader,
) -> UplinkUtilizationData | None:
    """Build aggregate leaf→spine uplink utilization timeseries (Section 4.2.2).

    Only meaningful for multi-tier topologies (clos) where leaf→spine
    uplinks exist.  Returns None for flat (single-switch) topologies.
    """
    _warn_on_telemetry_gaps("prepare_uplink_utilization", loader)
    # Flat topologies have no fabric uplinks
    topo_name = loader.topology_base_name()
    if "flat" in topo_name.lower():
        logger.info("prepare_uplink_utilization: flat topology has no uplinks")
        return None

    ts = loader.timeseries()
    if ts is None or ts.empty:
        logger.warning("prepare_uplink_utilization: no timeseries data")
        return None

    # Filter to egress (out_octets) metrics on uplinks
    out_patterns = (
        "gnmi_interface_out_octets",
        "interfaces_interface_state_counters_out_octets",
        # Subscribe-mode canonical name (followup #6).
        "fabricgym_iface_out_octets",
    )
    mask = pd.Series(False, index=ts.index)
    for pattern in out_patterns:
        mask = mask | ts["metric"].str.startswith(pattern, na=False)

    ts_out = ts.loc[mask].copy()
    if ts_out.empty:
        logger.warning("prepare_uplink_utilization: no out_octets metrics")
        return None

    # Exclude management/loopback before classification
    ts_out = filter_fabric_interfaces(ts_out, interface_col="interface")
    ts_out = _drop_host_series(ts_out, loader)
    if ts_out.empty:
        return None

    # Classify interfaces from topology link map (per-run topology.json).
    topo_map = _load_topology_artifact(loader)
    if topo_map and topo_map.uplink_ifaces:
        uplink_ifaces = topo_map.uplink_ifaces
    else:
        # Fallback: use all active fabric interfaces
        logger.warning("prepare_uplink_utilization: no link map, using all active interfaces")
        active_ranges = ts_out.groupby("interface", observed=True)["value"].agg(
            lambda s: s.max() - s.min()
        )
        uplink_ifaces = list(active_ranges[active_ranges > 0].index)
    if not uplink_ifaces:
        logger.warning("prepare_uplink_utilization: no uplink interfaces found")
        return None

    ts_uplink = ts_out[ts_out["interface"].isin(uplink_ifaces)].copy()

    ts_rated = compute_rate(
        ts_uplink,
        metric_col="metric",
        value_col="value",
        time_col="timestamp",
        group_cols=["node", "interface"],
    )
    if ts_rated.empty:
        return None

    ts_rated["rate_gbps"] = bytes_to_gbps(ts_rated["rate"])
    ts_rated["timestamp_dt"] = ms_to_datetime(ts_rated["timestamp"])

    # Aggregate: sum rate across all uplinks per timestamp
    agg_df = (
        ts_rated.groupby("timestamp_dt", as_index=False)["rate_gbps"]
        .sum()
        .sort_values("timestamp_dt")
    )

    topo = loader.topology_name()
    return UplinkUtilizationData(
        df=agg_df,
        title=f"Aggregate Fabric Uplink Utilization — {topo}",
        y_label="Aggregate Uplink Rate (Gbps)",
    )


def prepare_pfc_statistics(
    loader: RunDataLoader,
) -> PFCStatisticsData | None:
    """Extract PFC pause frame statistics by tier (Section 4.2.3).

    Looks for gNMI MAC pause frame counters, or any source's priority-pause
    and PFC frame counters, in the timeseries data.
    """
    _warn_on_telemetry_gaps("prepare_pfc_statistics", loader)
    ts = loader.timeseries()
    if ts is None or ts.empty:
        logger.warning("prepare_pfc_statistics: no timeseries data")
        return None

    mask = pd.Series(False, index=ts.index)
    for pattern in PFC_METRIC_PATTERNS:
        mask = mask | ts["metric"].str.contains(pattern, case=False, na=False)

    pfc_df = ts.loc[mask].copy()
    if pfc_df.empty:
        logger.info("prepare_pfc_statistics: no PFC metrics found")
        return None

    def _tier_for(node_str: str) -> str:
        if "spine" in node_str.lower():
            return "Spine"
        if "leaf" in node_str.lower():
            return "Leaf"
        return node_str

    # Tier totals: sum-of-last-value across every PFC metric (including
    # the global mac_pause_frames). Preserves the original behaviour for
    # backward compat / parquets that pre-date the priority-column fix.
    tier_totals: dict[str, float] = {}
    for node, group in pfc_df.groupby("node", observed=True):
        tier = _tier_for(str(node))
        last_vals = group.groupby("metric", observed=True)["value"].last()
        tier_totals[tier] = tier_totals.get(tier, 0.0) + float(last_vals.sum())

    if not tier_totals:
        return None

    # Per-priority breakdown: only meaningful for the SONiC per-priority
    # PFC counters (`fabricgym_pfc_*_priority_pkts`), and only when the
    # parquet actually carries a `priority` column populated by the
    # post-fix exporter. Older parquets drop through with
    # `per_priority=None` and the renderer falls back to single bars.
    per_priority: dict[str, dict[str, float]] | None = None
    if "priority" in pfc_df.columns:
        prio_df = pfc_df[
            pfc_df["metric"].str.contains("priority_pkts", na=False)
            & pfc_df["priority"].notna()
            & (pfc_df["priority"] != "")
        ]
        if not prio_df.empty:
            per_priority = {}
            # Take the LAST value per (node, priority, metric, interface)
            # to collapse the timeseries down to one number per series,
            # then sum across interface so the priority breakdown reflects
            # the tier-wide pause traffic (not just the last interface
            # alphabetically — a bug if we'd grouped without interface).
            last_per_series = (
                prio_df.groupby(["node", "priority", "metric", "interface"], observed=True)["value"]
                .last()
                .reset_index()
            )
            for (node, prio), group in last_per_series.groupby(["node", "priority"], observed=True):
                tier = _tier_for(str(node))
                bucket = per_priority.setdefault(tier, {})
                bucket[str(prio)] = bucket.get(str(prio), 0.0) + float(group["value"].sum())

    topo = loader.topology_name()
    return PFCStatisticsData(
        tiers=list(tier_totals.keys()),
        pause_frames=list(tier_totals.values()),
        per_priority=per_priority,
        title=f"PFC Pause Frames by Tier — {topo}",
    )


def queue_watermark_peak(loader: RunDataLoader) -> float | None:
    """``queue_counter_peak`` for the shared-buffer watermark."""
    return queue_counter_peak(loader, SHARED_WATERMARK_COUNTER.metric)


def prepare_buffer_occupancy(
    loader: RunDataLoader, counter: QueueBufferCounter = SHARED_WATERMARK_COUNTER
) -> BufferOccupancyData | None:
    """Extract one per-queue buffer counter for Section 4.3.

    Reads ``counter.metric`` from the timeseries parquet. The watermark
    counters are SAI's peak queue depth between polls (reset on read), so
    each sample is the worst occupancy in its poll window; the current
    occupancy is a snapshot at the poll. We collapse to per-(timestamp,
    queue) max-across-interfaces, which surfaces *which queues* see
    pressure without flooding the chart with one line per (port, queue)
    pair.

    Returns ``None`` when the counter has no rows in the parquet (the
    switch doesn't expose it, or the run predates the per-queue
    subscribe). Returns ``None`` after threshold filtering if no queue
    ever crossed the noise floor.
    """
    _warn_on_telemetry_gaps("prepare_buffer_occupancy", loader)
    df = _queue_counter_rows(loader, counter.metric)
    if df is None:
        logger.info("prepare_buffer_occupancy: no queue rows in parquet", metric=counter.metric)
        return None

    peak_per_queue_full: dict[str, float] = (
        df.groupby("queue", observed=True)["value"].max().astype(float).to_dict()
    )
    active_queues = {
        q for q, peak in peak_per_queue_full.items() if peak >= BUFFER_OCCUPANCY_NOISE_FLOOR_BYTES
    }
    if not active_queues:
        logger.info(
            "prepare_buffer_occupancy: no queue crossed noise floor",
            metric=counter.metric,
            noise_floor_bytes=BUFFER_OCCUPANCY_NOISE_FLOOR_BYTES,
        )
        return None

    df = df[df["queue"].isin(active_queues)]

    peak_per_queue = {q: peak_per_queue_full[q] for q in sorted(active_queues, key=int)}
    peak_interface_per_queue: dict[str, str] = {}
    for q in peak_per_queue:
        q_rows = df[df["queue"] == q]
        idx = q_rows["value"].idxmax()
        peak_interface_per_queue[q] = str(q_rows.loc[idx, "interface"])

    collapsed = (
        df.groupby(["timestamp", "queue"], as_index=False, observed=True)["value"]
        .max()
        .rename(columns={"value": "bytes"})
    )
    collapsed["timestamp_dt"] = pd.to_datetime(collapsed["timestamp"], unit="ms", utc=True)
    collapsed = collapsed[["timestamp_dt", "queue", "bytes"]].sort_values(["timestamp_dt", "queue"])

    topo = loader.topology_name()
    return BufferOccupancyData(
        df=collapsed,
        peak_per_queue=peak_per_queue,
        peak_interface_per_queue=peak_interface_per_queue,
        title=f"Buffer Occupancy ({counter.label.capitalize()}) — {topo}",
    )


def _warn_on_telemetry_gaps(fn_name: str, loader: RunDataLoader) -> None:
    """Emit a structured warning if any target-health gap overlaps the
    loader's data window. Helper for prepare_* time-series functions
    that read gnmic-derived parquet rows.
    """
    if is_unmonitored(loader):
        logger.warning("telemetry_unmonitored_run", prepare_fn=fn_name)
        return
    unrecorded = unrecorded_nodes(loader)
    if unrecorded:
        logger.warning("telemetry_nodes_unrecorded", prepare_fn=fn_name, unrecorded=unrecorded)
    gaps = compute_target_health_gaps(loader)
    if not gaps:
        return
    targets = sorted({g.target for g in gaps})
    logger.warning(
        "telemetry_gaps_in_plot_window",
        prepare_fn=fn_name,
        targets=targets,
        gap_count=len(gaps),
        total_down_seconds=round(sum(g.duration_s for g in gaps), 1),
    )


# ===================================================================
# Comparison (multi-fabric) prepare_* functions
# ===================================================================


def prepare_summary_table(
    loaders: list[RunDataLoader],
) -> SummaryTableData | None:
    """Build multi-fabric summary table rows."""
    if not loaders:
        logger.warning("prepare_summary_table: no loaders provided")
        return None

    rows: list[dict] = []
    for loader in loaders:
        manifest = loader.manifest()
        topology = manifest.get("topology", {})
        metrics = manifest.get("metrics", {})
        sweep = metrics.get("sweep_results", [])
        workload = manifest.get("workload", {})

        fabric_name = topology.get("name", "unknown")

        if sweep:
            # .get(key, default) only substitutes default when the key is
            # absent; explicit None values (e.g. workloads with no link-rate
            # denominator emit bandwidth_utilization_pct=null) fall through
            # and crash np.mean. Filter Nones explicitly.
            utilizations = [
                u for u in (r.get("bandwidth_utilization_pct") for r in sweep) if u is not None
            ]
            bandwidths = [
                bw
                for bw in (
                    (r.get("effective_bandwidth_gbps") or r.get("throughput_gbps")) for r in sweep
                )
                if bw is not None
            ]
            mean_bw = float(np.mean(bandwidths)) if bandwidths else 0.0
            max_bw = float(np.max(bandwidths)) if bandwidths else 0.0
            std_bw = float(np.std(bandwidths, ddof=1)) if len(bandwidths) > 1 else 0.0
            mean_util = float(np.mean(utilizations)) if utilizations else None
        else:
            raw = metrics.get("raw_metrics", {})
            mean_bw = float(raw.get("effective_bandwidth_gbps", 0) or 0)
            max_bw = mean_bw
            std_bw = 0.0
            mean_util = float(raw.get("bandwidth_utilization_pct", 0) or 0)

        cv_values = [r.get("jct_cv_pct") for r in sweep if r.get("jct_cv_pct") is not None]
        mean_cv = float(np.mean(cv_values)) if cv_values else None

        ci_lowers = [r.get("ci_95_lower") for r in sweep if r.get("ci_95_lower") is not None]
        ci_uppers = [r.get("ci_95_upper") for r in sweep if r.get("ci_95_upper") is not None]
        if ci_lowers and ci_uppers and len(ci_lowers) == len(sweep):
            ci_str = f"[{np.mean(ci_lowers):.2f}, {np.mean(ci_uppers):.2f}]"
        else:
            ci_str = None

        row: dict = {
            "fabric_name": fabric_name,
            "mean_bandwidth_gbps": round(mean_bw, 2),
            "max_bandwidth_gbps": round(max_bw, 2),
            "std_dev_gbps": round(std_bw, 2),
            "utilization_pct": round(mean_util, 1) if mean_util is not None else "—",
            "cv_pct": round(mean_cv, 2) if mean_cv is not None else "—",
            "ci_95": ci_str or "—",
            "message_sizes": len(sweep),
            "repetitions": workload.get("repetitions", "N/A"),
        }
        rows.append(row)

    return SummaryTableData(rows=rows)
