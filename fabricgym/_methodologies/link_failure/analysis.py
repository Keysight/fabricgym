"""Pure analysis for the link-failure methodology: stall, P99, zero-impact, summary.

No I/O. Inputs are the per-interval byte counts iperf3 reports for each
flow and the per-iteration records the sweep driver collects.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any, Optional

from fabricgym._domain.workloads.flows import Interval

# An interval is "starved" when its rate is below this fraction of the flow's
# own reference rate. The reference is the median rate of the intervals that
# carried anything, i.e. how fast the flow goes when it moves. A percentile of
# *all* intervals would collapse to zero when a stall dominates the flow, which
# is exactly the case that matters (a flow black-holed for ~50 s of a ~55 s run).
STALL_FRACTION = 0.05


def percentile(values: Sequence[float], q: float) -> float:
    """Linear-interpolated percentile, ``q`` in [0, 100]."""
    if not values:
        raise ValueError("percentile of an empty sequence")
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q / 100.0
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def _flow_stall_s(intervals: Sequence[Interval]) -> float:
    # The last interval is the partial one a fixed-byte transfer ends on.
    body = list(intervals[:-1])
    if not body:
        return 0.0
    moving = [i.rate for i in body if i.rate > 0]
    if not moving:
        return 0.0  # never moved: idle, not stalled
    reference = statistics.median(moving)
    threshold = reference * STALL_FRACTION
    longest = run = 0.0
    for interval in body:
        run = run + interval.seconds if interval.rate < threshold else 0.0
        longest = max(longest, run)
    return longest


def stall_seconds(flows: Sequence[Sequence[Interval]]) -> float:
    """Longest stretch of starved intervals on any flow, in seconds."""
    return max((_flow_stall_s(f) for f in flows), default=0.0)


@dataclass(frozen=True)
class IterationRecord:
    """One iteration of the collective, as the sweep driver records it."""

    location: str
    cycle: int
    index: int
    is_fault: bool
    jct_s: float
    stall_s: float
    retransmits: int
    inject_delay_s: Optional[float] = None
    t_inject_ns: Optional[int] = None
    t_restore_ns: Optional[int] = None
    down_s: Optional[float] = None
    """How long the link stayed down, bracketing the adapter calls (fault iterations only)."""
    cycle_steady_median_s: Optional[float] = None
    """Median JCT of the steady iterations in this fault's own cycle (fault iterations only)."""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def summarize(records: Sequence[IterationRecord], *, discard_first: int = 1) -> dict[str, Any]:
    """Score one failure location's run.

    The steady baseline is every non-fault iteration, pooled across cycles,
    minus the first ``discard_first`` iterations of the run (connection
    setup). A failure iteration is zero-impact when its JCT does not exceed
    the baseline P99.
    """
    if not records:
        raise ValueError("no records")
    steady = [r for r in records[discard_first:] if not r.is_fault]
    faults = [r for r in records if r.is_fault]
    if not steady:
        raise ValueError("no steady iterations to build a baseline from")
    if not faults:
        raise ValueError("no fault iterations to score")
    p99 = percentile([r.jct_s for r in steady], 99)
    steady_retx = statistics.median(r.retransmits for r in steady)
    zero_impact = [r for r in faults if r.jct_s <= p99]
    fault_jcts = [r.jct_s for r in faults]
    summary = {
        "location": records[0].location,
        "steady_n": len(steady),
        "steady_p50_s": percentile([r.jct_s for r in steady], 50),
        "steady_p99_s": p99,
        "fault_n": len(faults),
        "fault_jct_median_s": statistics.median(fault_jcts),
        "fault_jct_max_s": max(fault_jcts),
        "zero_impact_fraction": len(zero_impact) / len(faults),
        "stall_median_s": statistics.median(r.stall_s for r in faults),
        "stall_max_s": max(r.stall_s for r in faults),
        "retransmits_median": statistics.median(r.retransmits for r in faults),
        # Steady iterations retransmit too (parallel flows at line rate), so a
        # fault iteration's count means nothing without the baseline beside it.
        "steady_retransmits_median": steady_retx,
        "excess_retransmits_median": statistics.median(r.retransmits for r in faults) - steady_retx,
    }
    # Host load drifts on a shared machine, which makes a pooled P99 misleading; the
    # steady iterations of the same cycle are adjacent in time and so are not.
    ratios = [r.jct_s / r.cycle_steady_median_s for r in faults if r.cycle_steady_median_s]
    if ratios:
        summary["jct_vs_cycle_steady_median"] = statistics.median(ratios)
        summary["jct_vs_cycle_steady_max"] = max(ratios)
    return summary
