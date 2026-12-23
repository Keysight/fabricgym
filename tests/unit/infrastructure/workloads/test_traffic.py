"""TrafficRunner end to end over faked hosts: real create_ranks, patterns, engine and results.

Only the per-host executors and the clocks are faked (``_iperf3_fakes.wire_lab``).
"""

from pathlib import Path
from statistics import fmean

import pytest

from fabricgym._application.exceptions import WorkloadError
from fabricgym._application.traffic_results import read_flow_table
from fabricgym._domain.workload import Workload
from fabricgym._infrastructure.workloads.traffic import TrafficRunner

from ._iperf3_fakes import FakePopen, host_ip, make_topology, wire_lab

pytestmark = pytest.mark.unit

QN = "fabricgym.traffic"
FIXTURES = Path(__file__).parent / "fixtures" / "iperf3"


def _workload(repetitions: int = 1, **params) -> Workload:
    return Workload(
        kind="traffic",
        message_sizes_mb=[256],
        repetitions=repetitions,
        extra={QN: params},
    )


def _run(topology, artifacts_dir: Path | None = None, repetitions: int = 1, **params):
    runner = TrafficRunner(QN, artifacts_dir=artifacts_dir)
    return runner.run(_workload(repetitions, **params), topology)


TWO_LEAVES = ["leaf0", "leaf0", "leaf1", "leaf1"]


def test_pairs_is_the_default_pattern_one_pair_at_a_time(monkeypatch):
    # Distinct, asymmetric Gbps per (sender, receiver): a dropped pair changes the mean.
    table = {(s, r): float(1 + s * 3 + r) for s in range(3) for r in range(3) if s != r}
    lab = wire_lab(monkeypatch, 3, gbps=lambda s, r: table[(s, r)])

    metrics = _run(make_topology(3))

    assert len(lab.phases) == 6
    assert all(len(phase) == 1 for phase in lab.phases)
    assert sorted(p[0] for p in lab.phases) == sorted((f"h{s}", f"h{r}") for s, r in table)
    assert metrics.throughput_gbps == pytest.approx(fmean(table.values()))


def test_parallel_reaches_iperf3(monkeypatch):
    lab = wire_lab(monkeypatch, 2)

    _run(make_topology(2), pattern="pairs", duration=7, parallel=2)

    assert lab.execs[0].interactive == [f"iperf3 -c {host_ip(1)} -p 5201 -t 7 -P 2 -i 0 -J"]


def test_message_sizes_never_multiply_runs(monkeypatch):
    lab = wire_lab(monkeypatch, 2)
    workload = Workload(
        kind="traffic", message_sizes_mb=[1, 4], repetitions=2, extra={QN: {"pattern": "pairs"}}
    )

    metrics = TrafficRunner(QN).run(workload, make_topology(2))

    assert len(lab.phases) == 2 * 2  # 2 pairs x 2 repetitions; the sizes never multiply runs
    assert not any(" -n " in c for c in lab.clients)
    assert metrics.sweep_results == []


def test_bisection_runs_planned_pairs_concurrently(monkeypatch):
    lab = wire_lab(monkeypatch, 4, gbps=lambda s, r: float(s + 1))

    metrics = _run(make_topology(4, leaves=TWO_LEAVES), pattern="bisection")

    assert lab.phases == [[("h0", "h2"), ("h1", "h3")]]
    assert lab.execs[0].interactive[0].startswith(f"iperf3 -c {host_ip(2)} -p 5201 -t 10 -P 4")
    assert lab.execs[1].interactive[0].startswith(f"iperf3 -c {host_ip(3)} -p 5201 -t 10 -P 4")
    assert lab.execs[2].interactive == lab.execs[3].interactive == []
    assert metrics.throughput_gbps == pytest.approx(1.0 + 2.0)  # aggregate, not a mean
    assert metrics.bandwidth_utilization_pct is None


def test_incast_receiver_gets_one_port_per_sender(monkeypatch):
    lab = wire_lab(monkeypatch, 3)

    metrics = _run(make_topology(3), pattern="incast")

    servers = sorted(c for c in lab.log if c.startswith("iperf3 -s"))
    target = lab.phases[0][0][1]
    ip = host_ip(int(target[1:]))
    assert servers == [f"iperf3 -s -B {ip} -p 5201 -D", f"iperf3 -s -B {ip} -p 5202 -D"]
    assert metrics.throughput_gbps == pytest.approx(2.0)
    assert metrics.bandwidth_utilization_pct == pytest.approx(2.0)  # 2 of 100 measured


def test_timed_pattern_refuses_sizes(monkeypatch):
    lab = wire_lab(monkeypatch, 4)

    with pytest.raises(WorkloadError, match="--sizes applies to ring and all-to-all only"):
        _run(make_topology(4, leaves=TWO_LEAVES), pattern="bisection", sizes="256")

    assert lab.silent


def test_fixed_bytes_pattern_needs_sizes(monkeypatch):
    lab = wire_lab(monkeypatch, 3)

    with pytest.raises(WorkloadError, match="pass --sizes"):
        _run(make_topology(3), pattern="ring", sizes=None)

    assert lab.silent


@pytest.mark.parametrize("sizes", ["0", "-1", "x", ","])
def test_bad_sizes_refused(monkeypatch, sizes):
    lab = wire_lab(monkeypatch, 3)

    with pytest.raises(WorkloadError, match="--sizes"):
        _run(make_topology(3), pattern="ring", sizes=sizes)

    assert lab.silent


def test_ring_sizes_are_bytes_per_flow_deduplicated(monkeypatch):
    lab = wire_lab(monkeypatch, 3)

    metrics = _run(make_topology(3), repetitions=2, pattern="ring", sizes="4,4,1")

    assert len(lab.phases) == 2 * 2  # sizes {1, 4} x 2 repetitions, one ring phase each
    assert all(len(phase) == 3 for phase in lab.phases)
    assert sum("-n 1048576 " in c for c in lab.clients) == 3 * 2
    assert sum("-n 4194304 " in c for c in lab.clients) == 3 * 2
    assert not any(" -t " in c for c in lab.clients)
    assert [row["message_size_mb"] for row in metrics.sweep_results] == [1.0, 4.0]
    assert len(metrics.fct_samples) == 3 * 2 * 2


def test_runs_without_measured_bandwidth(monkeypatch):
    wire_lab(monkeypatch, 2, gbps=lambda _s, _r: 5.0)

    metrics = _run(make_topology(2, measured_bandwidth_gbps=None), pattern="pairs")

    assert metrics.throughput_gbps == pytest.approx(5.0)
    assert metrics.bandwidth_utilization_pct is None


def test_udp_needs_rate(monkeypatch):
    lab = wire_lab(monkeypatch, 2)

    with pytest.raises(WorkloadError, match="--rate"):
        _run(make_topology(2), udp=True, rate=None)

    assert lab.silent


def test_rate_without_udp_refused(monkeypatch):
    lab = wire_lab(monkeypatch, 2)

    with pytest.raises(WorkloadError, match="--rate applies to --udp only"):
        _run(make_topology(2), rate=10.0)

    assert lab.silent


def test_udp_rate_is_per_sender(monkeypatch):
    udp = (FIXTURES / "udp.json").read_text()
    lab = wire_lab(
        monkeypatch,
        2,
        popen=lambda clock, _s, _r, _c: FakePopen(clock, stdout=udp, finish_after_s=1.0),
    )

    metrics = _run(make_topology(2), udp=True, rate=10.0, parallel=4)

    assert all(" -P 4 -u -b 2.5G " in c for c in lab.clients)  # 4 streams x 2.5 = 10 per sender
    assert metrics.retransmits is None


def test_udp_rate_is_split_across_a_senders_concurrent_flows(monkeypatch):
    udp = (FIXTURES / "udp.json").read_text()
    lab = wire_lab(
        monkeypatch,
        3,
        popen=lambda clock, _s, _r, _c: FakePopen(clock, stdout=udp, finish_after_s=1.0),
    )

    _run(make_topology(3), pattern="all-to-all", sizes="1", udp=True, rate=10.0, parallel=2)

    # Each host sends to the other two at once: 10 / 2 flows / 2 streams = 2.5 per stream.
    assert len(lab.clients) == 6
    assert all(" -P 2 -u -b 2.5G " in c for c in lab.clients)


@pytest.mark.parametrize("pattern", ["ring", "all-to-all"])
def test_fixed_bytes_pattern_refuses_duration(monkeypatch, pattern):
    lab = wire_lab(monkeypatch, 3)

    with pytest.raises(
        WorkloadError, match="--duration applies to pairs, bisection and incast only"
    ):
        _run(make_topology(3), pattern=pattern, sizes="1", duration=20)

    assert lab.silent


def test_timed_pattern_defaults_to_ten_seconds(monkeypatch):
    lab = wire_lab(monkeypatch, 2)

    _run(make_topology(2), pattern="pairs", duration=None)

    assert all(" -t 10 " in c for c in lab.clients)


def test_timed_pattern_takes_duration(monkeypatch):
    lab = wire_lab(monkeypatch, 3)

    _run(make_topology(3), pattern="incast", duration=20)

    assert lab.clients and all(" -t 20 " in c for c in lab.clients)


def test_pattern_error_becomes_workload_error(monkeypatch):
    lab = wire_lab(monkeypatch, 2)

    with pytest.raises(WorkloadError, match="incast needs at least 3 hosts") as exc_info:
        _run(make_topology(2), pattern="incast")

    assert isinstance(exc_info.value.__cause__, ValueError)
    assert lab.silent


def test_bisection_without_leaves_refused(monkeypatch):
    lab = wire_lab(monkeypatch, 4)

    with pytest.raises(WorkloadError, match="at least two leaves"):
        _run(make_topology(4), pattern="bisection")

    assert lab.silent


def test_unknown_pattern_refused(monkeypatch):
    lab = wire_lab(monkeypatch, 2)

    with pytest.raises(WorkloadError, match="unknown traffic pattern 'mesh'"):
        _run(make_topology(2), pattern="mesh")

    assert lab.silent


def test_writes_flow_table_when_artifacts_dir(monkeypatch, tmp_path):
    wire_lab(monkeypatch, 3, gbps=lambda s, _r: float(s + 1))

    metrics = _run(
        make_topology(3, leaves=["leaf0", "leaf0", "leaf1"]), tmp_path, pattern="bisection"
    )

    rows = read_flow_table(tmp_path / "flows.csv")
    assert [(r["sender"], r["receiver"], r["status"]) for r in rows] == [
        ("h0", "h2", "ok"),
        ("h1", "", "idle"),
    ]
    assert metrics.artifacts == {"flows": "artifacts/flows.csv"}


def test_no_table_without_artifacts_dir(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    wire_lab(monkeypatch, 2)

    metrics = _run(make_topology(2))

    assert metrics.artifacts == {}
    assert list(tmp_path.iterdir()) == []


def test_checks_iperf3_version_before_servers(monkeypatch):
    lab = wire_lab(monkeypatch, 2)

    _run(make_topology(2))

    first_server = next(i for i, c in enumerate(lab.log) if c.startswith("iperf3 -s"))
    assert lab.log.index("which iperf3") < lab.log.index("iperf3 --version") < first_server


def test_old_iperf3_refused_before_traffic(monkeypatch):
    lab = wire_lab(monkeypatch, 2, banner="iperf 3.9 (cJSON 1.7.13)\n")

    with pytest.raises(WorkloadError, match="iperf3 3.9 on h0 is older than the required 3.16"):
        _run(make_topology(2))

    assert not any(c.startswith("iperf3 -s") for c in lab.log)
    assert lab.clients == []


def test_failed_flow_fails_the_run_naming_the_pair(monkeypatch):
    def popen(clock, sender, receiver, _command):
        if (sender, receiver) == (1, 2):
            return FakePopen(clock, stderr="iperf3: error - no route to host", returncode=1)
        return FakePopen(clock, stdout="", finish_after_s=None)

    wire_lab(monkeypatch, 3, popen=popen)

    with pytest.raises(WorkloadError, match="h1 -> h2.*no route to host"):
        _run(make_topology(3), pattern="all-to-all", sizes="1")


def test_jct_is_wall_time_of_all_reps(monkeypatch):
    wire_lab(monkeypatch, 2)

    metrics = _run(make_topology(2), repetitions=3)

    # 2 pairs x 3 reps, each phase a 1 s server settle plus ~1 s of flow.
    assert metrics.jct_seconds >= 2 * 3 * 2.0
