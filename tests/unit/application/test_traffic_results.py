"""Result shaping: per-flow results to WorkloadMetrics, sweep rows and the flow CSV."""

from __future__ import annotations

from pathlib import Path

import pytest

from fabricgym._application.traffic_patterns import Pattern
from fabricgym._application.traffic_results import (
    FLOWS_ARTIFACT,
    Rep,
    read_flow_table,
    to_metrics,
    write_flow_table,
)
from fabricgym._domain.workloads.flows import FlowResult, PhaseResult

pytestmark = pytest.mark.unit


def _flow(
    gbps: float = 10.0,
    seconds: float = 1.0,
    sender: str = "h1",
    receiver: str = "h2",
    **kw: object,
) -> FlowResult:
    nbytes = int(gbps * 1e9 / 8 * seconds)
    return FlowResult(
        sender=sender,
        receiver=receiver,
        delivered_bytes=nbytes,
        seconds=seconds,
        retransmits=kw.get("retransmits", 0),  # type: ignore[arg-type]
        lost_packets=None,
        packets=None,
        intervals=[],
    )


def _rep(phases: list[PhaseResult], index: int = 0, size_mb: float | None = None) -> Rep:
    return Rep(index=index, size_mb=size_mb, phases=phases)


def _single(*gbps: float, seconds: float = 1.0) -> Rep:
    return _rep([PhaseResult(seconds, [_flow(g, seconds) for g in gbps])])


def test_headline_pairs_is_mean_per_pair() -> None:
    phases = [PhaseResult(1.0, [_flow(g)]) for g in (10, 20, 30)]
    m = to_metrics(Pattern.PAIRS, [_rep(phases)], measured_gbps=None, wall_seconds=3.0)
    assert m.throughput_gbps == pytest.approx(20.0)


def test_headline_bisection_and_incast_sum() -> None:
    m = to_metrics(Pattern.BISECTION, [_single(10, 15)], measured_gbps=None, wall_seconds=1.0)
    assert m.throughput_gbps == pytest.approx(25.0)
    reps = [_single(25), _single(35)]
    m = to_metrics(Pattern.INCAST, reps, measured_gbps=None, wall_seconds=2.0)
    assert m.throughput_gbps == pytest.approx(30.0)


def test_headline_ring_total_bytes_over_phase_time() -> None:
    flows = [
        FlowResult("a", "b", 1_000_000_000, 1.0, 0, None, None, []),
        FlowResult("b", "a", 1_000_000_000, 2.0, 0, None, None, []),
    ]
    rep = _rep([PhaseResult(2.0, flows)])
    m = to_metrics(Pattern.RING, [rep], measured_gbps=None, wall_seconds=2.0)
    assert m.throughput_gbps == pytest.approx(8.0)


def test_utilisation_only_where_honest() -> None:
    pairs = _rep([PhaseResult(1.0, [_flow(5)])])
    incast = _single(9)
    got = to_metrics(Pattern.PAIRS, [pairs], measured_gbps=10, wall_seconds=1.0)
    assert got.bandwidth_utilization_pct == pytest.approx(50.0)
    got = to_metrics(Pattern.INCAST, [incast], measured_gbps=10, wall_seconds=1.0)
    assert got.bandwidth_utilization_pct == pytest.approx(90.0)
    for pattern in (Pattern.BISECTION, Pattern.RING, Pattern.ALL_TO_ALL):
        got = to_metrics(pattern, [_single(9)], measured_gbps=10, wall_seconds=1.0)
        assert got.bandwidth_utilization_pct is None
    got = to_metrics(Pattern.PAIRS, [pairs], measured_gbps=None, wall_seconds=1.0)
    assert got.bandwidth_utilization_pct is None


def test_jct_is_wall_seconds() -> None:
    m = to_metrics(Pattern.RING, [_single(5)], measured_gbps=None, wall_seconds=7.5)
    assert m.jct_seconds == 7.5


def test_fct_samples_fixed_bytes_only() -> None:
    rep = _rep([PhaseResult(2.0, [_flow(5, 1.5), _flow(5, 2.0)])])
    ring = to_metrics(Pattern.RING, [rep], measured_gbps=None, wall_seconds=2.0)
    assert ring.fct_samples == [1.5, 2.0]
    pairs = to_metrics(Pattern.PAIRS, [rep], measured_gbps=None, wall_seconds=2.0)
    assert pairs.fct_samples == []


def test_sweep_rows_per_size() -> None:
    reps = [
        _rep([PhaseResult(1.0, [_flow(8, 1.0)])], 0, 1),
        _rep([PhaseResult(3.0, [_flow(8, 3.0)])], 1, 1),
        _rep([PhaseResult(4.0, [_flow(8, 4.0)])], 2, 4),
    ]
    m = to_metrics(Pattern.RING, reps, measured_gbps=None, wall_seconds=8.0)
    assert [r["message_size_mb"] for r in m.sweep_results] == [1, 4]
    first = m.sweep_results[0]
    assert first["repetitions"] == 2
    assert first["jct_mean"] == pytest.approx(2.0)
    assert first["jct_min"] == pytest.approx(1.0)
    assert first["jct_max"] == pytest.approx(3.0)
    assert first["jct_samples"] == [1.0, 3.0]
    assert first["throughput_gbps"] == pytest.approx(8.0)
    assert all(r["jct_min"] > 0 for r in m.sweep_results)


def test_timed_patterns_have_no_sweep_rows() -> None:
    m = to_metrics(Pattern.BISECTION, [_single(5)], measured_gbps=None, wall_seconds=1.0)
    assert m.sweep_results == []


def test_total_bytes_is_delivered() -> None:
    m = to_metrics(Pattern.BISECTION, [_single(8, 8)], measured_gbps=None, wall_seconds=1.0)
    assert m.total_data_transferred_bytes == 2_000_000_000


def test_flow_table_round_trip(tmp_path: Path) -> None:
    flows = [
        _flow(8, 1.0, "h1", "h2", retransmits=3),
        FlowResult("h2", "h1", 5, 1.0, None, 2, 10, [], status="ok"),
    ]
    path = tmp_path / "flows.csv"
    write_flow_table([_rep([PhaseResult(1.0, flows)], 0, 4.0)], path, idle=["h9"])
    rows = read_flow_table(path)
    assert len(rows) == 3
    assert rows[0]["retransmits"] == "3"
    assert rows[0]["size_mb"] == "4.0"
    assert rows[1]["retransmits"] == ""
    assert rows[1]["lost_packets"] == "2"
    assert rows[2]["sender"] == "h9"
    assert rows[2]["receiver"] == ""
    assert rows[2]["status"] == "idle"


def test_flows_artifact_declared() -> None:
    assert FLOWS_ARTIFACT.slug == "flows"
    assert FLOWS_ARTIFACT.name == "Per-flow results"
    assert FLOWS_ARTIFACT.show_in_results_show


def test_fct_samples_pool_every_flow_in_rep_order() -> None:
    reps = [
        _rep([PhaseResult(2.0, [_flow(5, 1.5), _flow(5, 2.0)])], 0, 1),
        _rep([PhaseResult(3.0, [_flow(5, 2.5), _flow(5, 3.0)])], 1, 1),
    ]
    m = to_metrics(Pattern.RING, reps, measured_gbps=None, wall_seconds=5.0)
    assert m.fct_samples == [1.5, 2.0, 2.5, 3.0]


@pytest.mark.parametrize(
    ("reps", "message"),
    [
        ([], "no repetitions"),
        ([Rep(0, None, [PhaseResult(1.0, [])])], "has no flows"),
        ([Rep(0, None, [])], "has no flows"),
        ([Rep(0, None, [PhaseResult(0.0, [_flow()])])], "non-positive duration"),
    ],
)
@pytest.mark.parametrize("pattern", list(Pattern))
def test_unreportable_input_raises(pattern: Pattern, reps: list[Rep], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        to_metrics(pattern, reps, measured_gbps=None, wall_seconds=1.0)
