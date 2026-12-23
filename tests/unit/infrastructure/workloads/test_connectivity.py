"""ConnectivityRunner end to end over faked hosts: real create_ranks, patterns, engine and results.

Only the per-host executors and the clocks are faked (``_iperf3_fakes.wire_lab``).
"""

import pytest

from fabricgym._application.exceptions import WorkloadError
from fabricgym._application.traffic_results import read_flow_table
from fabricgym._domain.workload import Workload
from fabricgym._infrastructure.workloads.connectivity import (
    AT_SPEED_FRACTION,
    ConnectivityRunner,
)

from ._iperf3_fakes import FakePopen, make_topology, wire_lab

pytestmark = pytest.mark.unit


def _run(topology, artifacts_dir=None, repetitions=1):
    workload = Workload(kind="connectivity", message_sizes_mb=[1], repetitions=repetitions)
    return ConnectivityRunner(artifacts_dir=artifacts_dir).run(workload, topology)


def test_threshold_is_half_of_measured():
    assert AT_SPEED_FRACTION == 0.5


def test_each_pair_2s_single_stream(monkeypatch):
    lab = wire_lab(monkeypatch, 3)

    _run(make_topology(3))

    assert all(c.endswith(" --connect-timeout 3000 -t 2 -P 1 -i 0 -J") for c in lab.clients)
    assert len(lab.clients) == 6
    assert [len(p) for p in lab.phases] == [1] * 6  # one pair at a time
    assert sorted(p[0] for p in lab.phases) == sorted(
        (f"h{s}", f"h{r}") for s in range(3) for r in range(3) if s != r
    )


def test_servers_started_once(monkeypatch):
    lab = wire_lab(monkeypatch, 3)

    _run(make_topology(3), repetitions=2)

    servers = [c for c in lab.log if c.startswith("iperf3 -s")]
    assert len(servers) == 6 and len(set(servers)) == 6  # one per ordered pair, once
    assert len(lab.clients) == 12
    # Servers outlive each phase: only clients are killed between pairs, and the
    # run ends by stopping everything.
    last_server = max(i for i, c in enumerate(lab.log) if c.startswith("iperf3 -s"))
    first_client = min(i for i, c in enumerate(lab.log) if c.startswith("iperf3 -c"))
    assert last_server < first_client
    kills = [c for ex in lab.execs for c in ex.commands if "pkill" in c]
    assert any("iperf3 -c" not in c for c in kills)  # the final stop-all is not client-only
    assert lab.log.index(kills[0]) > first_client


def test_unreachable_pair_fails_after_writing_table(monkeypatch, tmp_path):
    def popen(clock, sender, receiver, _command):
        if (sender, receiver) == (1, 2):
            return FakePopen(clock, stderr="iperf3: error - connection refused", returncode=1)
        return FakePopen(clock, stdout=_ok_json(clock), finish_after_s=1.0)

    def _ok_json(_clock):
        from ._iperf3_fakes import tcp_json

        return tcp_json(1.0)

    wire_lab(monkeypatch, 3, popen=popen)

    with pytest.raises(WorkloadError, match="unreachable") as exc_info:
        _run(make_topology(3), tmp_path)

    assert "h1" in str(exc_info.value) and "h2" in str(exc_info.value)
    rows = read_flow_table(tmp_path / "flows.csv")
    status = {(r["sender"], r["receiver"]): r["status"] for r in rows}
    assert status[("h1", "h2")] == "unreachable"
    assert len(rows) == 6


def test_every_unreachable_pair_is_named(monkeypatch):
    def popen(clock, sender, receiver, _command):
        if receiver == 2:
            return FakePopen(clock, stderr="iperf3: error - unable to connect", returncode=1)
        from ._iperf3_fakes import tcp_json

        return FakePopen(clock, stdout=tcp_json(1.0), finish_after_s=1.0)

    wire_lab(monkeypatch, 3, popen=popen)

    with pytest.raises(WorkloadError) as exc_info:
        _run(make_topology(3))

    message = str(exc_info.value)
    assert "h0 -> h2" in message and "h1 -> h2" in message and "h0 -> h1" not in message


def test_connect_timeout_is_a_named_unreachable_pair(monkeypatch, tmp_path):
    """A blackholed pair: iperf3's --connect-timeout ends it as "unable to connect"."""
    from pathlib import Path

    from ._iperf3_fakes import tcp_json

    fixtures = Path(__file__).parent / "fixtures" / "iperf3"
    timed_out = (fixtures / "connect_timeout.json").read_text()

    def popen(clock, sender, receiver, _command):
        if (sender, receiver) == (0, 1):
            return FakePopen(clock, stdout=timed_out, returncode=1, finish_after_s=3.0)
        return FakePopen(clock, stdout=tcp_json(1.0), finish_after_s=1.0)

    wire_lab(monkeypatch, 2, popen=popen)

    with pytest.raises(WorkloadError, match=r"1 of 2 pairs unreachable: h0 -> h1"):
        _run(make_topology(2), tmp_path)

    status = {
        (r["sender"], r["receiver"]): r["status"] for r in read_flow_table(tmp_path / "flows.csv")
    }
    assert status == {("h0", "h1"): "unreachable", ("h1", "h0"): "slow"}  # 1 of 100 Gbit/s


def test_never_finishing_client_times_out_naming_the_pair(monkeypatch):
    from ._iperf3_fakes import tcp_json

    def popen(clock, sender, receiver, _command):
        if (sender, receiver) == (1, 0):
            return FakePopen(clock, finish_after_s=None)
        return FakePopen(clock, stdout=tcp_json(1.0), finish_after_s=1.0)

    wire_lab(monkeypatch, 2, popen=popen)

    with pytest.raises(WorkloadError, match=r"timed out.*h1 -> h0") as exc_info:
        _run(make_topology(2))

    assert "h0 -> h1" not in str(exc_info.value)


def test_table_written_when_a_later_pair_fails_otherwise(monkeypatch, tmp_path):
    """One unreachable pair, then a non-connect failure: the table still lands, then it raises."""
    from ._iperf3_fakes import tcp_json

    def popen(clock, sender, receiver, _command):
        if (sender, receiver) == (0, 1):
            return FakePopen(clock, stderr="iperf3: error - connection refused", returncode=1)
        if (sender, receiver) == (1, 2):
            return FakePopen(clock, stdout="not json", finish_after_s=1.0)
        return FakePopen(clock, stdout=tcp_json(1.0), finish_after_s=1.0)

    lab = wire_lab(monkeypatch, 3, popen=popen)

    with pytest.raises(WorkloadError, match=r"h1 -> h2 produced no JSON"):
        _run(make_topology(3), tmp_path)

    rows = read_flow_table(tmp_path / "flows.csv")
    ran_before_failure = lab.phases[: lab.phases.index([("h1", "h2")])]
    expected = {pair for phase in ran_before_failure for pair in phase}
    assert {(r["sender"], r["receiver"]) for r in rows} == expected
    assert {r["status"] for r in rows if (r["sender"], r["receiver"]) == ("h0", "h1")} == {
        "unreachable"
    }
    assert ("h1", "h2") not in {(r["sender"], r["receiver"]) for r in rows}


def test_no_table_when_no_pair_ran(monkeypatch, tmp_path):
    def boom(command):
        if command.startswith("iperf3 -s"):
            from fabricgym._infrastructure.workloads.executor import ExecutionError

            raise ExecutionError("bind failed")
        from ._iperf3_fakes import ok

        return ok(command, "iperf 3.16 (cJSON 1.7.15)\n" if command == "iperf3 --version" else "")

    lab = wire_lab(monkeypatch, 2)
    for ex in lab.execs:
        ex.responder = boom

    with pytest.raises(WorkloadError, match="could not start iperf3 server"):
        _run(make_topology(2), tmp_path)

    assert not (tmp_path / "flows.csv").exists()


def test_other_flow_error_propagates(monkeypatch):
    def popen(clock, sender, receiver, _command):
        return FakePopen(clock, stdout="not json", finish_after_s=1.0)

    wire_lab(monkeypatch, 2, popen=popen)

    with pytest.raises(WorkloadError, match="produced no JSON") as exc_info:
        _run(make_topology(2))

    assert "unreachable" not in str(exc_info.value)


def test_slow_pair_reported_not_failed(monkeypatch, tmp_path):
    wire_lab(monkeypatch, 2, gbps=lambda s, _r: 4.0 if s == 0 else 10.0)

    metrics = _run(make_topology(2, measured_bandwidth_gbps=10.0), tmp_path)

    status = {
        (r["sender"], r["receiver"]): r["status"] for r in read_flow_table(tmp_path / "flows.csv")
    }
    assert status == {("h0", "h1"): "slow", ("h1", "h0"): "at-speed"}
    assert metrics.throughput_gbps == pytest.approx(7.0)
    assert metrics.artifacts == {"flows": "artifacts/flows.csv"}


def test_half_of_measured_is_at_speed(monkeypatch, tmp_path):
    wire_lab(monkeypatch, 2, gbps=lambda _s, _r: 5.0)

    _run(make_topology(2, measured_bandwidth_gbps=10.0), tmp_path)

    assert {r["status"] for r in read_flow_table(tmp_path / "flows.csv")} == {"at-speed"}


def test_unjudged_without_measured_bandwidth(monkeypatch, tmp_path):
    wire_lab(monkeypatch, 2)

    metrics = _run(make_topology(2, measured_bandwidth_gbps=None), tmp_path)

    assert {r["status"] for r in read_flow_table(tmp_path / "flows.csv")} == {"unjudged"}
    assert metrics.bandwidth_utilization_pct is None


def test_metrics_are_per_pair_means(monkeypatch):
    wire_lab(monkeypatch, 2, gbps=lambda s, _r: 2.0 if s == 0 else 4.0)

    metrics = _run(make_topology(2))

    assert metrics.throughput_gbps == pytest.approx(3.0)
    assert metrics.bandwidth_utilization_pct == pytest.approx(3.0)  # 3 of 100 measured
    assert metrics.total_data_transferred_bytes > 0
    assert metrics.jct_seconds > 0


def test_no_table_without_artifacts_dir(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    wire_lab(monkeypatch, 2)

    metrics = _run(make_topology(2))

    assert metrics.artifacts == {}
    assert list(tmp_path.iterdir()) == []


def test_one_host_refused_before_any_process(monkeypatch):
    lab = wire_lab(monkeypatch, 1)

    with pytest.raises(WorkloadError, match="at least 2 hosts"):
        _run(make_topology(1))

    assert lab.silent


def test_old_iperf3_refused_before_traffic(monkeypatch):
    lab = wire_lab(monkeypatch, 2, banner="iperf 3.9 (cJSON 1.7.13)\n")

    with pytest.raises(WorkloadError, match="iperf3 3.9 on h0 is older than the required 3.16"):
        _run(make_topology(2))

    assert not any(c.startswith("iperf3 -s") for c in lab.log)


def test_servers_are_stopped_after_a_failed_run(monkeypatch):
    def popen(clock, sender, receiver, _command):
        return FakePopen(clock, stderr="iperf3: error - connection refused", returncode=1)

    lab = wire_lab(monkeypatch, 2, popen=popen)

    with pytest.raises(WorkloadError):
        _run(make_topology(2))

    assert any("iperf3 -c" not in c for ex in lab.execs for c in ex.commands if "pkill" in c)


def test_definition_declares_what_the_smoke_needs():
    from fabricgym._infrastructure.workloads.connectivity import workload_definition as d

    assert (d.vendor, d.name) == ("fabricgym", "connectivity")
    assert d.params == [] and d.smoke == {"repetitions": 1}
    assert d.telemetry == [] and d.traffic_check is None
    assert [a.slug for a in d.artifacts] == ["flows"]
    assert d.shared_overrides["message_sizes"].hidden
