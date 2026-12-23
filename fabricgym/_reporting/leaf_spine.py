"""Bytes sent on leaf-spine links, one row per interface and sample interval.

A fairness measure over a leaf-spine fabric scores how evenly traffic spread
over the links between the two tiers, so the source keeps those interfaces
and no others: a host-facing leaf port carries the workload's own ingress,
and counting it would swamp the spread being measured. Each row is the
growth of the interface's out-octets counter between two consecutive
samples, with the interval taken from the samples' own timestamps.
"""

from __future__ import annotations

import pandas as pd

from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.handles import source_handle
from fabricgym._reporting.sources import SourceSpec

OUT_OCTETS_METRIC = "fabricgym_iface_out_octets"
LEAF_SPINE_COLUMNS = [
    "fabric",
    "timestamp_ms",
    "node",
    "interface",
    "peer_node",
    "direction",
    "bytes",
    "interval_s",
]
# An interval longer than this many times the median is a telemetry gap, not
# a measurement: the bytes it holds were sent over an unknown stretch.
_GAP_FACTOR = 2.0

LEAF_SPINE_BYTES = source_handle(
    "fabricgym.leaf_spine_bytes",
    LEAF_SPINE_COLUMNS,
    empty="No leaf-spine byte counts available.",
)
"""Handle for the core leaf-spine byte source.

One row per leaf-spine interface and sample interval: ``bytes`` is the
growth of the out-octets counter over ``interval_s`` seconds, ending at
``timestamp_ms``. ``direction`` is ``leaf_to_spine`` or ``spine_to_leaf``;
no other interface appears. Intervals that straddle a counter reset or a
telemetry gap are dropped and counted in ``df.attrs["dropped_intervals"]``.

Since: v1.0.0
"""


def _directed_ports(topology: dict) -> dict[tuple[str, str], tuple[str, str]]:
    """``(node, interface)`` -> ``(peer_node, direction)`` for leaf-spine ports."""
    roles = {n.get("name"): n.get("role") for n in topology.get("nodes") or []}
    out: dict[tuple[str, str], tuple[str, str]] = {}
    for link in topology.get("links") or []:
        ends = (
            (link.get("src_node"), link.get("src_port")),
            (link.get("dst_node"), link.get("dst_port")),
        )
        for (node, port), (peer, _) in (ends, ends[::-1]):
            if not node or not port:
                continue
            if roles.get(node) == "leaf" and roles.get(peer) == "spine":
                out[(node, port)] = (peer, "leaf_to_spine")
            elif roles.get(node) == "spine" and roles.get(peer) == "leaf":
                out[(node, port)] = (peer, "spine_to_leaf")
    return out


def build_leaf_spine_bytes(loader: RunDataLoader) -> pd.DataFrame | None:
    """Per-interval out-octet deltas on the run's leaf-spine interfaces.

    Returns None when the run has no timeseries, no topology artifact, or no
    out-octets samples on a leaf-spine interface.
    """
    ts = loader.timeseries()
    topology = loader.topology_artifact()
    if ts is None or ts.empty or topology is None or "metric" not in ts.columns:
        return None
    ports = _directed_ports(topology)
    samples = ts[ts["metric"] == OUT_OCTETS_METRIC]
    if samples.empty or not ports:
        return None

    frames: list[pd.DataFrame] = []
    for (node, interface), group in samples.groupby(
        ["node", "interface"], sort=True, observed=True
    ):
        key = (str(node), str(interface))
        if key not in ports:
            continue
        # A NaN counter is a missing sample, not a reading: leave it out, so the
        # interval across it runs between the neighbouring real samples and is
        # judged by the gap rule below like any other long interval.
        group = group.dropna(subset=["timestamp", "value"])
        group = group.sort_values("timestamp").drop_duplicates("timestamp")
        peer, direction = ports[key]
        frames.append(
            pd.DataFrame(
                {
                    "timestamp_ms": group["timestamp"].to_numpy()[1:],
                    "bytes": group["value"].diff().to_numpy()[1:],
                    "interval_s": group["timestamp"].diff().to_numpy()[1:] / 1000.0,
                    "node": key[0],
                    "interface": key[1],
                    "peer_node": peer,
                    "direction": direction,
                }
            )
        )
    if not frames:
        return None
    df = pd.concat(frames, ignore_index=True)
    if df.empty:
        return None

    median = float(df["interval_s"].median())
    # NaN cannot occur here (missing samples were left out above), so every
    # dropped interval is a negative delta or a gap, each counted once.
    bad = (df["bytes"] < 0) | (df["interval_s"] > _GAP_FACTOR * median)
    out = df[~bad].copy()
    out["fabric"] = loader.topology_name()
    out["bytes"] = out["bytes"].astype("int64")
    out = out[LEAF_SPINE_COLUMNS].reset_index(drop=True)
    out.attrs["dropped_intervals"] = int(bad.sum())
    return out


SOURCE = SourceSpec(
    name=LEAF_SPINE_BYTES,
    builder=build_leaf_spine_bytes,
    grain="run",
    description="Bytes sent per sample interval on each leaf-spine interface, in both directions.",
)
