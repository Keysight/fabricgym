"""Default check for whether a run put traffic on the fabric."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from fabricgym._domain.workloads.registry import TrafficVerdict

_SWEEP_KEYS = ("busbw_gbps", "algbw_gbps")


def _candidates(metrics: Mapping[str, Any]) -> Iterator[tuple[str, float]]:
    for key in ("throughput_gbps", "total_data_transferred_bytes"):
        value = metrics.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            yield key, float(value)
    for i, row in enumerate(metrics.get("sweep_results") or []):
        if not isinstance(row, Mapping):
            continue
        for key in _SWEEP_KEYS:
            value = row.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                yield f"sweep_results[{i}].{key}", float(value)


def traffic_flowed(metrics: Mapping[str, Any]) -> TrafficVerdict:
    """Report whether a run's metrics show traffic.

    The default ``traffic_check``. Traffic flowed when any bandwidth or
    byte value in the standard metrics block is above zero:
    ``throughput_gbps``, ``total_data_transferred_bytes``, or a sweep
    row's ``busbw_gbps`` or ``algbw_gbps``.

    Args:
        metrics: The ``metrics`` block of a run manifest.

    Returns:
        A verdict whose reason names the value found, or says there was
        no bandwidth or byte count in the run's metrics.

    Since: v1.0.0
    """
    seen = list(_candidates(metrics))
    for name, value in seen:
        if value > 0:
            return TrafficVerdict(True, f"{name} is {value:g}")
    if not seen:
        return TrafficVerdict(False, "no bandwidth or byte count in the run's metrics")
    return TrafficVerdict(False, "; ".join(f"{n} is {v:g}" for n, v in seen[:4]))
