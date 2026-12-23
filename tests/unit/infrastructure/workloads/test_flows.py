"""Unit tests for the iperf3 flow engine: parser and phase runner."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from fabricgym._infrastructure.workloads import flows as flows_module
from fabricgym._infrastructure.workloads.coordinator import RankInfo
from fabricgym._infrastructure.workloads.executor import ExecutionError
from fabricgym._infrastructure.workloads.flows import (
    FlowError,
    FlowSpec,
    parse_iperf3_json,
    run_phase,
    start_servers,
    stop_iperf3,
)
from tests.unit.infrastructure.workloads._iperf3_fakes import (
    FakeClock,
    FakeInteractiveExecutor,
    FakePopen,
)

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parent / "fixtures" / "iperf3"


def _fixture(name: str) -> str:
    return (FIXTURES / f"{name}.json").read_text()


class TestParse:
    def test_parse_tcp_reads_receiver_side(self):
        text = _fixture("tcp_timed")
        doc = json.loads(text)
        result = parse_iperf3_json(text, sender="h1", receiver="h2")

        assert result.sender == "h1"
        assert result.receiver == "h2"
        assert result.delivered_bytes == doc["end"]["sum_received"]["bytes"]
        assert result.seconds == doc["end"]["sum_received"]["seconds"]
        assert result.sent_bytes == doc["end"]["sum_sent"]["bytes"]
        assert result.retransmits == doc["end"]["sum_sent"]["retransmits"]
        assert result.lost_packets is None
        assert result.packets is None
        assert len(result.intervals) == len(doc["intervals"])
        assert [i.nbytes for i in result.intervals] == [i["sum"]["bytes"] for i in doc["intervals"]]
        assert result.status == "ok"
        assert result.gbps == pytest.approx(
            doc["end"]["sum_received"]["bytes"] * 8 / doc["end"]["sum_received"]["seconds"] / 1e9
        )

    def test_parse_bytes_mode(self):
        result = parse_iperf3_json(_fixture("tcp_bytes"), sender="h1", receiver="h2")

        assert result.delivered_bytes == 1048576

    def test_parse_udp_reads_server_loss(self):
        """The UDP fixture carries ``end.sum_received`` (iperf3 3.19.1 reports the
        server's view there), so delivered bytes and loss are read from it directly
        and the sent-times-fraction fallback is not exercised."""
        text = _fixture("udp")
        doc = json.loads(text)
        result = parse_iperf3_json(text, sender="h1", receiver="h2")

        received = doc["end"]["sum_received"]
        assert received["lost_packets"] > 0
        assert result.lost_packets == received["lost_packets"]
        assert result.packets == received["packets"]
        assert result.retransmits is None
        assert result.delivered_bytes == received["bytes"]
        assert result.seconds == received["seconds"]

    def test_parse_udp_without_receiver_block_scales_sent_bytes(self):
        doc = json.loads(_fixture("udp"))
        del doc["end"]["sum_received"]
        doc["end"]["sum"].update(bytes=1000, packets=100, lost_packets=25, seconds=2.0)
        doc["end"]["sum_sent"].update(bytes=1000, seconds=2.0)
        result = parse_iperf3_json(json.dumps(doc), sender="h1", receiver="h2")

        assert result.delivered_bytes == 750
        assert result.lost_packets == 25
        assert result.packets == 100

    def test_parse_refused_is_unreachable(self):
        with pytest.raises(FlowError) as excinfo:
            parse_iperf3_json(_fixture("refused"), sender="h1", receiver="h2")

        assert excinfo.value.unreachable is True
        message = str(excinfo.value)
        assert "h1" in message
        assert "h2" in message
        assert "Connection refused" in message

    def test_parse_other_iperf3_error_is_not_unreachable(self):
        text = json.dumps({"start": {}, "intervals": [], "end": {}, "error": "bad window"})
        with pytest.raises(FlowError) as excinfo:
            parse_iperf3_json(text, sender="h1", receiver="h2")

        assert excinfo.value.unreachable is False
        assert "bad window" in str(excinfo.value)

    def test_parse_connect_timeout_is_unreachable(self):
        # Real iperf3 3.19 output for `--connect-timeout 1000` to a blackholed address.
        with pytest.raises(FlowError, match="h1 -> h2.*Operation timed out") as excinfo:
            parse_iperf3_json(_fixture("connect_timeout"), sender="h1", receiver="h2")

        assert excinfo.value.unreachable is True

    def test_parse_tcp_without_retransmits_field_is_none(self):
        doc = json.loads(_fixture("tcp_timed"))
        del doc["end"]["sum_sent"]["retransmits"]

        result = parse_iperf3_json(json.dumps(doc), sender="h1", receiver="h2")

        assert result.retransmits is None

    def test_parse_non_json_raises(self):
        with pytest.raises(FlowError) as excinfo:
            parse_iperf3_json("iperf3: nope", sender="h1", receiver="h2")

        assert excinfo.value.unreachable is False
        assert "h1" in str(excinfo.value)

    def test_parse_missing_end_block_raises(self):
        with pytest.raises(FlowError, match="h2"):
            parse_iperf3_json('{"start": {}, "intervals": []}', sender="h1", receiver="h2")


STOP = "pkill -9 iperf3 || true"
STOP_CLIENTS = "pkill -9 -f '[i]perf3 -c' || true"


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr(
        flows_module, "time", SimpleNamespace(sleep=fake.sleep, time_ns=lambda: 1_700_000_000)
    )
    return fake


def run_phase_fake(clock: FakeClock, flows, **kwargs):
    return run_phase(flows, clock=clock, **kwargs)


def _rank(i: int, factory=None, *, responder=None) -> RankInfo:
    executor = FakeInteractiveExecutor(f"h{i}", factory, responder)
    return RankInfo(i, f"h{i}", f"192.0.2.{i + 10}", cast(Any, executor))


def _finishing(clock: FakeClock, after_s: float, *, stdout: str | None = None):
    text = stdout if stdout is not None else _fixture("tcp_timed")
    return lambda _command: FakePopen(clock, stdout=text, finish_after_s=after_s)


def _never(clock: FakeClock):
    return lambda _command: FakePopen(clock, finish_after_s=None)


def _commands(rank: RankInfo) -> list[str]:
    return cast(FakeInteractiveExecutor, rank.executor).commands


class TestFlowSpec:
    def test_needs_exactly_one_of_duration_and_bytes(self):
        a, b = _rank(0), _rank(1)
        with pytest.raises(ValueError, match="exactly one"):
            FlowSpec(a, b, 5201)
        with pytest.raises(ValueError, match="exactly one"):
            FlowSpec(a, b, 5201, duration_s=1, nbytes=1)

    def test_client_command(self):
        a, b = _rank(0), _rank(1)
        timed = FlowSpec(a, b, 5201, duration_s=10, streams=4)
        sized = FlowSpec(a, b, 5201, nbytes=1048576)
        udp = FlowSpec(a, b, 5201, duration_s=10, streams=4, udp_rate_gbps=10)

        assert timed.client_command() == "iperf3 -c 192.0.2.11 -p 5201 -t 10 -P 4 -i 0 -J"
        assert sized.client_command() == "iperf3 -c 192.0.2.11 -p 5201 -n 1048576 -P 1 -i 0.1 -J"
        assert "-t" not in sized.client_command().split()
        assert "-u -b 2.5G" in udp.client_command()
        assert "--connect-timeout" not in timed.client_command()

    def test_client_command_carries_connect_timeout(self):
        a, b = _rank(0), _rank(1)
        spec = FlowSpec(a, b, 5201, duration_s=2, connect_timeout_ms=3000)

        assert spec.client_command() == (
            "iperf3 -c 192.0.2.11 -p 5201 --connect-timeout 3000 -t 2 -P 1 -i 0 -J"
        )

    def test_timed_flows_take_no_interval_reports_and_sized_flows_every_100ms(self):
        # iperf3 (3.16 through 3.22.1) runs its interval reports, and its
        # test-end timer behind them, on the main thread, and each report reads
        # TCP_INFO from every stream: on a fast host a timed test overruns its
        # -t by seconds, or never ends with a sub-second -i. A byte-count flow
        # ends from its byte count, so it keeps fine samples.
        a, b = _rank(0), _rank(1)

        assert FlowSpec(a, b, 5201, duration_s=3).interval() == 0.0
        assert FlowSpec(a, b, 5201, nbytes=1024).interval() == 0.1
        assert FlowSpec(a, b, 5201, duration_s=3, interval_s=0.5).interval() == 0.5


class TestServers:
    def test_start_servers_one_per_flow_port(self):
        a, b = _rank(0), _rank(1)
        start_servers([FlowSpec(a, b, 5201, duration_s=1), FlowSpec(a, b, 5202, duration_s=1)])

        assert _commands(b) == [
            "iperf3 -s -B 192.0.2.11 -p 5201 -D",
            "iperf3 -s -B 192.0.2.11 -p 5202 -D",
        ]
        assert _commands(a) == []

    def test_start_servers_failure_names_receiver(self):
        def boom(_command):
            raise ExecutionError("docker exec failed")

        a, b = _rank(0), _rank(1, responder=boom)
        with pytest.raises(FlowError, match="h1"):
            start_servers([FlowSpec(a, b, 5201, duration_s=1)])

    def test_stop_iperf3_once_per_host(self):
        a, b = _rank(0), _rank(1)
        stop_iperf3([a, b, a])

        assert _commands(a) == [STOP]
        assert _commands(b) == [STOP]


class TestRunPhase:
    def test_runs_flows_and_stops_everything(self, clock):
        a = _rank(0, _finishing(clock, 1.0))
        b = _rank(1)
        result = run_phase_fake(clock, [FlowSpec(a, b, 5201, duration_s=1)])

        assert [(f.sender, f.receiver) for f in result.flows] == [("h0", "h1")]
        assert result.flows[0].delivered_bytes > 0
        assert result.inject_ns is None
        assert result.injected_in_flight is None
        assert a.executor.interactive == ["iperf3 -c 192.0.2.11 -p 5201 -t 1 -P 1 -i 0 -J"]
        assert _commands(b)[0] == "iperf3 -s -B 192.0.2.11 -p 5201 -D"
        assert _commands(a)[-1] == STOP
        assert _commands(b)[-1] == STOP

    def test_one_failed_flow_fails_and_stops_everything(self, clock):
        receiver = _rank(9)
        error = json.dumps({"start": {}, "intervals": [], "end": {}, "error": "bad window"})
        s0 = _rank(0, _never(clock))
        s1 = _rank(1, lambda _c: FakePopen(clock, stdout=error, returncode=1, finish_after_s=0.5))
        s2 = _rank(2, _never(clock))
        specs = [
            FlowSpec(s0, receiver, 5201, duration_s=10),
            FlowSpec(s1, receiver, 5202, duration_s=10),
            FlowSpec(s2, receiver, 5203, duration_s=10),
        ]

        with pytest.raises(FlowError) as excinfo:
            run_phase_fake(clock, specs)

        assert "h1 -> h9" in str(excinfo.value)
        assert "bad window" in str(excinfo.value)
        for rank in (s0, s1, s2, receiver):
            assert STOP in _commands(rank)
        assert s0.executor.popens[0].killed
        assert s2.executor.popens[0].killed

    def test_nonzero_exit_without_json_names_pair_and_stderr(self, clock):
        a = _rank(
            0,
            lambda _c: FakePopen(
                clock, stdout="", stderr="exec failed: no such file", returncode=127
            ),
        )
        b = _rank(1)

        with pytest.raises(FlowError, match=r"h0 -> h1.*127.*no such file"):
            run_phase_fake(clock, [FlowSpec(a, b, 5201, duration_s=1)])

    def test_refused_flow_is_unreachable(self, clock):
        a = _rank(0, _finishing(clock, 0.0, stdout=_fixture("refused")))
        b = _rank(1)

        with pytest.raises(FlowError) as excinfo:
            run_phase_fake(clock, [FlowSpec(a, b, 5201, duration_s=1)])

        assert excinfo.value.unreachable is True

    def test_client_start_failure_names_pair(self, clock):
        def boom(_command):
            raise ExecutionError("docker exec failed")

        a, b = _rank(0, boom), _rank(1)
        with pytest.raises(FlowError, match="h0 -> h1"):
            run_phase_fake(clock, [FlowSpec(a, b, 5201, duration_s=1)])
        assert _commands(b)[-1] == STOP

    def test_manage_servers_false_starts_and_stops_nothing(self, clock):
        a = _rank(0, _finishing(clock, 1.0))
        b = _rank(1)
        run_phase_fake(clock, [FlowSpec(a, b, 5201, duration_s=1)], manage_servers=False)

        assert _commands(b) == []
        assert _commands(a) == [STOP_CLIENTS]

    def test_manage_servers_false_failed_flow_kills_only_clients(self, clock):
        both = _rank(0, _never(clock))  # sends and receives, with a caller-owned server
        peer = _rank(
            1, lambda _c: FakePopen(clock, stderr="boom", returncode=1, finish_after_s=0.5)
        )
        specs = [
            FlowSpec(both, peer, 5201, duration_s=10),
            FlowSpec(peer, both, 5202, duration_s=10),
        ]

        with pytest.raises(FlowError, match="h1 -> h0"):
            run_phase_fake(clock, specs, manage_servers=False)

        for rank in (both, peer):
            assert _commands(rank) == [STOP_CLIENTS]

    def test_seconds_is_first_start_to_last_finish(self, clock):
        receiver = _rank(9)
        fast = _rank(0, _finishing(clock, 1.0))
        slow = _rank(1, _finishing(clock, 3.0))
        result = run_phase_fake(
            clock,
            [
                FlowSpec(fast, receiver, 5201, duration_s=1),
                FlowSpec(slow, receiver, 5202, duration_s=1),
            ],
        )

        assert result.seconds == 3.0

    def test_phase_timeout(self, clock):
        a = _rank(0, _never(clock))
        b = _rank(1)

        with pytest.raises(FlowError, match="timed out after 5"):
            run_phase_fake(clock, [FlowSpec(a, b, 5201, duration_s=1)], timeout_s=5)

        assert a.executor.popens[0].killed
        assert STOP in _commands(a)

    def test_phase_timeout_names_the_unfinished_pairs(self, clock):
        receiver = _rank(9)
        done = _rank(0, _finishing(clock, 1.0))
        stuck = _rank(1, _never(clock))
        specs = [
            FlowSpec(done, receiver, 5201, duration_s=1),
            FlowSpec(stuck, receiver, 5202, duration_s=1),
        ]

        with pytest.raises(FlowError) as excinfo:
            run_phase_fake(clock, specs, timeout_s=5)

        message = str(excinfo.value)
        assert "timed out after 5" in message
        assert "h1 -> h9" in message
        assert "h0 -> h9" not in message
        assert excinfo.value.unreachable is False

    @pytest.mark.parametrize(
        ("spec_args", "expected"),
        [
            ({"duration_s": 10}, "after 50"),
            ({"duration_s": 600}, "after 1230"),
            ({"nbytes": 1000}, "after 300"),
        ],
    )
    def test_default_timeout(self, clock, spec_args, expected):
        a, b = _rank(0, _never(clock)), _rank(1)

        with pytest.raises(FlowError, match=expected):
            run_phase_fake(clock, [FlowSpec(a, b, 5201, **spec_args)])

    def test_inject_fires_after_delay(self, clock):
        a = _rank(0, _finishing(clock, 4.0))
        b = _rank(1)
        fired: list[float] = []

        result = run_phase_fake(
            clock,
            [FlowSpec(a, b, 5201, duration_s=4)],
            inject=lambda: fired.append(clock()),
            inject_after_s=2.0,
        )

        assert len(fired) == 1
        assert 4.0 <= fired[0] < 6.0  # clients start at 2.0 (after the 1 s settle) + 2 s
        assert result.injected_in_flight is True
        assert result.inject_ns == 1_700_000_000

    def test_inject_after_all_flows_finished_is_not_in_flight(self, clock):
        a = _rank(0, _finishing(clock, 0.0))
        b = _rank(1)

        result = run_phase_fake(
            clock, [FlowSpec(a, b, 5201, duration_s=1)], inject=lambda: None, inject_after_s=0.0
        )

        assert result.injected_in_flight is False

    def test_inject_failure_propagates_and_cleans_up(self, clock):
        a = _rank(0, _never(clock))
        b = _rank(1)

        def inject() -> None:
            raise RuntimeError("tc failed")

        with pytest.raises(RuntimeError, match="tc failed"):
            run_phase_fake(clock, [FlowSpec(a, b, 5201, duration_s=1)], inject=inject)

        assert a.executor.popens[0].killed
        assert STOP in _commands(b)

    def test_no_flows_is_an_error(self):
        with pytest.raises(FlowError, match="no flows"):
            run_phase_fake(clock, [])
