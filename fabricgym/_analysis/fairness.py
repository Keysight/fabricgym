"""
Jain's fairness index over per-link byte counts, and the window helpers
that decide which samples feed it.

Input to the frame functions is a long frame with one row per link per
sample: ``timestamp_ms, node, interface, peer_node, direction, bytes,
interval_s``. A link is identified by ``(node, interface)``.
"""

from collections.abc import Sequence

import pandas as pd

_LINK = ["node", "interface"]


def jain_index(values: Sequence[float]) -> float | None:
    """
    Jain's fairness index ``(sum x)^2 / (n * sum x^2)`` of non-negative values.

    1.0 means every value is equal; 1/n means one value carries everything.

    Args:
        values: Per-link quantities, for example bytes carried.

    Returns:
        The index, or None when there are no values or they sum to zero
        (no traffic: fairness is undefined, not perfect).

    Since: v1.0.0
    """
    n = len(values)
    total = float(sum(values))
    if n == 0 or total == 0:
        return None
    return total * total / (n * float(sum(v * v for v in values)))


def random_hashing_expectation(flows: int, links: int) -> float:
    """
    Expected Jain index of ``flows`` flows hashed uniformly onto ``links`` links.

    Computed as ``m / (m + n - 1)`` for ``m`` flows and ``n`` links.

    Args:
        flows: Number of flows (m).
        links: Number of links (n).

    Returns:
        The expected index.

    Since: v1.0.0
    """
    return flows / (flows + links - 1)


def trim_window(
    rates: pd.DataFrame, start_ms: int, end_ms: int, *, uncertainty_ms: int
) -> pd.DataFrame:
    """
    Keep the samples whose whole interval lies inside the trimmed window.

    A sample covers ``[timestamp_ms - interval_s * 1000, timestamp_ms]``; it
    is kept when that interval is inside
    ``[start_ms + uncertainty_ms, end_ms - uncertainty_ms]``.

    Args:
        rates: Frame with ``timestamp_ms`` and ``interval_s`` columns.
        start_ms: Window start, in the frame's timestamp clock.
        end_ms: Window end.
        uncertainty_ms: Margin trimmed from each edge for clock uncertainty.

    Returns:
        The kept rows, in their original order.

    Since: v1.0.0
    """
    lo = start_ms + uncertainty_ms
    hi = end_ms - uncertainty_ms
    sample_start = rates["timestamp_ms"] - rates["interval_s"] * 1000
    keep = (sample_start >= lo) & (rates["timestamp_ms"] <= hi)
    return rates[keep]


def overall_jfi(rates: pd.DataFrame) -> pd.DataFrame:
    """
    Jain's index of per-link byte sums over all samples, per direction.

    Each link's bytes are summed over every sample in the frame, then the
    index is taken across the links of one direction. Trim the frame with
    [`trim_window`][fabricgym.analysis.trim_window] first to score only a
    measurement window.

    Args:
        rates: Frame with ``direction``, ``node``, ``interface`` and
            ``bytes`` columns.

    Returns:
        One row per direction with ``direction, jfi, n, total_bytes``;
        ``jfi`` is None when no bytes moved.

    Since: v1.0.0
    """
    rows = []
    for direction, group in rates.groupby("direction", sort=True):
        per_link = group.groupby(_LINK)["bytes"].sum()
        rows.append(
            {
                "direction": direction,
                "jfi": jain_index(per_link.tolist()),
                "n": len(per_link),
                "total_bytes": per_link.sum(),
            }
        )
    return pd.DataFrame(rows, columns=["direction", "jfi", "n", "total_bytes"])


def interval_jfi(rates: pd.DataFrame, *, min_fraction_of_median: float = 0.10) -> pd.DataFrame:
    """
    Jain's index per sample and direction, flagging samples too quiet to judge.

    A sample is ``excluded`` when its total bytes are below
    ``min_fraction_of_median`` of the median sample total of its direction,
    or when no bytes moved at all (the index is then undefined).

    Args:
        rates: Frame with ``timestamp_ms``, ``direction``, ``node``,
            ``interface`` and ``bytes`` columns.
        min_fraction_of_median: Exclusion threshold as a fraction of the
            direction's median sample total.

    Returns:
        One row per ``timestamp_ms, direction`` with
        ``jfi, n, total_bytes, excluded``.

    Since: v1.0.0
    """
    rows = []
    for (timestamp_ms, direction), group in rates.groupby(["timestamp_ms", "direction"], sort=True):
        per_link = group.groupby(_LINK)["bytes"].sum()
        jfi = jain_index(per_link.tolist())
        rows.append(
            {
                "timestamp_ms": timestamp_ms,
                "direction": direction,
                "jfi": float("nan") if jfi is None else jfi,
                "n": len(per_link),
                "total_bytes": per_link.sum(),
            }
        )
    out = pd.DataFrame(rows, columns=["timestamp_ms", "direction", "jfi", "n", "total_bytes"])
    median = out.groupby("direction")["total_bytes"].transform("median")
    out["excluded"] = (out["total_bytes"] < min_fraction_of_median * median) | (
        out["total_bytes"] == 0
    )
    return out
