"""Core's switch-counter vocabulary: the ``fabricgym_*`` metric names."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

METRIC_NAMES: Mapping[str, str] = MappingProxyType(
    {
        # Per-port interface counters, labelled `interface`.
        "fabricgym_iface_in_octets": "Bytes received on the port.",
        "fabricgym_iface_out_octets": "Bytes sent on the port.",
        "fabricgym_iface_in_unicast_pkts": "Unicast packets received on the port.",
        "fabricgym_iface_out_unicast_pkts": "Unicast packets sent on the port.",
        "fabricgym_iface_in_multicast_pkts": "Multicast packets received on the port.",
        "fabricgym_iface_out_multicast_pkts": "Multicast packets sent on the port.",
        "fabricgym_iface_in_broadcast_pkts": "Broadcast packets received on the port.",
        "fabricgym_iface_out_broadcast_pkts": "Broadcast packets sent on the port.",
        "fabricgym_iface_in_errors": "Received packets dropped as errored.",
        "fabricgym_iface_out_errors": "Packets that could not be sent because of errors.",
        "fabricgym_iface_in_discards": "Received packets discarded without an error.",
        "fabricgym_iface_out_discards": "Outbound packets discarded without an error.",
        "fabricgym_iface_in_mac_pause_frames": "MAC pause frames received on the port.",
        "fabricgym_iface_out_mac_pause_frames": "MAC pause frames sent on the port.",
        # Per-priority flow control, labelled `interface` and `priority` (0-7).
        "fabricgym_pfc_in_priority_pkts": "PFC frames received for the priority.",
        "fabricgym_pfc_out_priority_pkts": "PFC frames sent for the priority.",
        # Per-queue counters, labelled `interface` and `queue` (the queue index).
        "fabricgym_queue_shared_watermark_bytes": (
            "Highest shared-buffer bytes the queue has held (a watermark)."
        ),
        "fabricgym_queue_watermark_bytes": (
            "Highest buffer bytes the whole queue has held (a watermark)."
        ),
        "fabricgym_queue_current_occupancy_bytes": "Buffer bytes the queue holds now.",
        "fabricgym_queue_out_bytes": "Bytes the queue sent.",
        "fabricgym_queue_out_pkts": "Packets the queue sent.",
        "fabricgym_queue_dropped_bytes": "Bytes the queue dropped.",
        "fabricgym_queue_dropped_pkts": "Packets the queue dropped.",
        "fabricgym_queue_ecn_marked_bytes": "Bytes the queue marked with ECN congestion.",
        "fabricgym_queue_ecn_marked_pkts": "Packets the queue marked with ECN congestion.",
    }
)
"""Every ``fabricgym_*`` switch-counter metric a report may read, each with
its one-line meaning.

This is the vocabulary a NOS's telemetry profile maps its own counters onto:
its gNMI builder renames what the switch reports to these names, and reports
and the Parquet export read only these names, never a NOS's own. A counter is
a cumulative count unless its meaning says otherwise; the three buffer
occupancy metrics stay separate because platforms differ in which they
report, and a report decides which to chart. A NOS whose switch lacks a
counter leaves its metric absent rather than substituting another.

Since: v1.0.0
"""
