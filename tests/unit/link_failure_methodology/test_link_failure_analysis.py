"""Pure analysis for the link-failure methodology: stall, P99, zero-impact, summary."""

from __future__ import annotations

import pytest

from fabricgym._domain.workloads.flows import Interval
from fabricgym._methodologies.link_failure.analysis import (
    IterationRecord,
    percentile,
    stall_seconds,
    summarize,
)

pytestmark = pytest.mark.unit


def ivs(counts, seconds=0.1):
    """Intervals of equal duration from byte counts."""
    return [Interval(seconds, c) for c in counts]


STEADY = [1000] * 30


def test_percentile_interpolates_linearly():
    assert percentile([1.0, 2.0, 3.0, 4.0], 50) == pytest.approx(2.5)
    assert percentile([1.0, 2.0, 3.0, 4.0], 100) == 4.0
    assert percentile([5.0], 99) == 5.0


def test_percentile_rejects_empty():
    with pytest.raises(ValueError, match="empty"):
        percentile([], 99)


def test_no_stall_on_a_steady_flow():
    assert stall_seconds([ivs(STEADY + [10])]) == 0.0


def test_stall_is_the_longest_run_of_starved_intervals():
    flow = [1000] * 10 + [0] * 7 + [1000] * 5 + [0] * 2 + [1000] * 10 + [10]
    assert stall_seconds([ivs(flow)]) == pytest.approx(0.7)


def test_stall_ignores_the_final_partial_interval():
    assert stall_seconds([ivs([1000] * 20 + [1])]) == 0.0


def test_stall_covering_most_of_a_short_flow_is_still_found():
    # A median reference would be 0 here and miss the stall entirely.
    flow = [1000] * 3 + [0] * 12 + [1000] * 3 + [5]
    assert stall_seconds([ivs(flow)]) == pytest.approx(1.2)


def test_a_stall_that_dominates_the_flow_is_still_found():
    # The real failure: 3 s of traffic, then ~50 s of nothing, then a finish. Over 90% of the
    # intervals are empty, so any percentile-of-all-intervals reference collapses to zero.
    flow = [1000] * 30 + [0] * 500 + [1000] * 3 + [10]
    assert stall_seconds([ivs(flow)]) == pytest.approx(50.0)


def test_stall_is_the_worst_flow():
    clean = [1000] * 20 + [1]
    hit = [1000] * 5 + [0] * 4 + [1000] * 11 + [1]
    assert stall_seconds([ivs(clean), ivs(hit)]) == pytest.approx(0.4)


def test_stall_of_an_idle_flow_is_zero_not_everything():
    assert stall_seconds([ivs([0] * 21)]) == 0.0


def test_one_interval_spanning_a_long_stall_counts_its_real_duration():
    # iperf3 reports intervals from its send loop: a blocked sender yields ONE
    # interval covering the whole stall, not hundreds of empty 0.1 s ones.
    flow = ivs([1000] * 10) + [Interval(52.0, 2000)] + ivs([1000] * 10 + [10])
    assert stall_seconds([flow]) == pytest.approx(52.0)


def test_adjacent_starved_intervals_add_their_durations():
    flow = ivs([1000] * 10) + [Interval(2.0, 0), Interval(3.0, 5)] + ivs([1000] * 10 + [10])
    assert stall_seconds([flow]) == pytest.approx(5.0)


def _rec(cycle, idx, fault, jct, stall=0.0, retx=0, **kw):
    return IterationRecord(
        location="leaf1:eth1",
        cycle=cycle,
        index=idx,
        is_fault=fault,
        jct_s=jct,
        stall_s=stall,
        retransmits=retx,
        **kw,
    )


def _two_cycles():
    rows = [_rec(0, 0, False, 9.0)]  # warm-up outlier: dropped from the baseline
    rows += [_rec(0, i, False, 2.0 + 0.01 * i) for i in range(1, 4)]
    rows.append(_rec(0, 4, True, 3.5, stall=1.2, retx=40, t_inject_ns=10, t_restore_ns=20))
    rows += [_rec(1, i, False, 2.0 + 0.01 * i) for i in range(0, 4)]
    rows.append(_rec(1, 4, True, 2.02, stall=0.0, retx=0, t_inject_ns=30, t_restore_ns=40))
    return rows


def test_summary_baseline_drops_the_first_iteration_of_the_run():
    s = summarize(_two_cycles())
    assert s["steady_n"] == 7
    assert s["steady_p99_s"] < 2.1  # the 9.0 warm-up is excluded


def test_summary_zero_impact_is_a_fraction_of_fault_iterations():
    s = summarize(_two_cycles())
    assert s["fault_n"] == 2
    assert s["zero_impact_fraction"] == pytest.approx(0.5)  # 3.5 breaks P99, 2.02 doesn't


def test_summary_fault_and_stall_statistics():
    s = summarize(_two_cycles())
    assert s["fault_jct_max_s"] == 3.5
    assert s["stall_max_s"] == pytest.approx(1.2)
    assert s["retransmits_median"] == pytest.approx(20.0)
    assert s["location"] == "leaf1:eth1"


def test_summary_requires_both_kinds_of_iteration():
    with pytest.raises(ValueError, match="no fault"):
        summarize([_rec(0, 0, False, 2.0), _rec(0, 1, False, 2.0)])
    with pytest.raises(ValueError, match="steady"):
        summarize([_rec(0, 0, True, 2.0)])


def test_summary_reports_retransmits_against_the_steady_baseline():
    rows = [_rec(0, 0, False, 2.0, retx=900)]  # warm-up row: excluded from the baseline
    rows += [_rec(0, i, False, 2.0, retx=1000) for i in range(1, 4)]
    rows.append(_rec(0, 4, True, 3.0, retx=1600))
    s = summarize(rows)
    assert s["steady_retransmits_median"] == 1000
    assert s["excess_retransmits_median"] == 600


def test_summary_scores_each_fault_against_its_own_cycles_steady_median():
    # Host load drifted between cycles (2 s then 8 s): the pooled P99 is meaningless, the
    # per-cycle ratio is not.
    rows = [_rec(0, 0, False, 2.0)]
    rows += [_rec(0, i, False, 2.0) for i in range(1, 3)]
    rows.append(_rec(0, 3, True, 3.0, cycle_steady_median_s=2.0))
    rows += [_rec(1, i, False, 8.0) for i in range(0, 3)]
    rows.append(_rec(1, 3, True, 8.0, cycle_steady_median_s=8.0))
    s = summarize(rows)
    assert s["jct_vs_cycle_steady_median"] == pytest.approx(1.25)  # median of 1.5 and 1.0
    assert s["jct_vs_cycle_steady_max"] == pytest.approx(1.5)
