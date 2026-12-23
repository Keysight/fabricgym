"""Ring collective: ring order, iteration timing, fault landing, server lifetime."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from fabricgym._infrastructure.workloads import flows as flows_module
from fabricgym._infrastructure.workloads.coordinator import RankInfo
from fabricgym._infrastructure.workloads.flows import FlowError
from fabricgym._methodologies.link_failure import collective
from fabricgym._methodologies.link_failure.collective import Ring, parse_nbytes
from tests.unit.infrastructure.workloads._iperf3_fakes import (
    FakeClock,
    FakeInteractiveExecutor,
    FakePopen,
    client_target,
    tcp_json,
    wire_executors,
)

pytestmark = pytest.mark.unit

FIXTURE_RETRANSMITS = 280  # end.sum_sent.retransmits in the tcp_timed.json fixture


@pytest.fixture
def clock(monkeypatch):
    """One fake clock for the engine and the ring; nothing really sleeps."""
    fake = FakeClock()
    monkeypatch.setattr(
        flows_module, "time", SimpleNamespace(sleep=fake.sleep, time_ns=lambda: 1_700_000_000)
    )
    monkeypatch.setattr(collective, "time", SimpleNamespace(sleep=fake.sleep))
    real_run_phase = flows_module.run_phase
    monkeypatch.setattr(
        collective, "run_phase", lambda flows, **kw: real_run_phase(flows, clock=fake, **kw)
    )
    return fake


def _ranks(clock, n=3, *, flow_s=lambda i: 1.0, rc=lambda i: 0):
    """Hosts h0..hN-1 at 10.0.0.i whose clients run ``flow_s(i)`` seconds."""

    def factory(i):
        return lambda command: FakePopen(
            clock,
            stdout=tcp_json(1.0) if rc(i) == 0 else "",
            stderr="" if rc(i) == 0 else "iperf3: error - unable to send",
            returncode=rc(i),
            finish_after_s=flow_s(i),
        )

    return [
        RankInfo(i, f"h{i}", f"10.0.0.{i}", FakeInteractiveExecutor(f"h{i}", factory(i)))
        for i in range(n)
    ]


def test_ring_clients_target_the_next_host_and_wrap(clock):
    ranks = _ranks(clock)
    Ring(ranks, nbytes=1048576).run_iteration()
    targets = {r.name: [client_target(c) for c in r.executor.interactive] for r in ranks}
    assert targets == {"h0": ["10.0.0.1"], "h1": ["10.0.0.2"], "h2": ["10.0.0.0"]}
    for rank in ranks:
        [command] = rank.executor.interactive
        assert "-n 1048576" in command and "-p 5201" in command
        assert "-i 0.1" in command and command.endswith("-J")


def test_iteration_time_spans_all_flows_and_sums_retransmits(clock):
    ranks = _ranks(clock, flow_s=lambda i: 1.0 + i)
    result = Ring(ranks, nbytes=1048576).run_iteration()
    assert result.seconds == pytest.approx(3.0, abs=0.25)
    assert [(f.sender, f.receiver) for f in result.flows] == [
        ("h0", "h1"),
        ("h1", "h2"),
        ("h2", "h0"),
    ]
    assert sum(f.retransmits or 0 for f in result.flows) == 3 * FIXTURE_RETRANSMITS
    assert all(f.intervals for f in result.flows)


def test_hook_fires_mid_flight_after_the_delay(clock):
    fired = []
    result = Ring(_ranks(clock, flow_s=lambda i: 2.0), nbytes=1048576).run_iteration(
        inject=lambda: fired.append(clock()), inject_after_s=0.5
    )
    assert len(fired) == 1
    assert fired[0] - 1.0 >= 0.5  # the clock starts at 1.0
    assert result.injected_in_flight is True
    assert result.inject_ns is not None


def test_a_hook_whose_delay_outlasts_the_flows_never_fires_and_says_so(clock):
    fired = []
    result = Ring(_ranks(clock, flow_s=lambda i: 0.5), nbytes=1048576).run_iteration(
        inject=lambda: fired.append(True), inject_after_s=5.0
    )
    assert fired == []
    assert result.injected_in_flight is None
    assert result.inject_ns is None


def test_a_failed_client_fails_the_iteration(clock):
    ranks = _ranks(clock, rc=lambda i: 1 if i == 0 else 0)
    with pytest.raises(FlowError, match="h0 -> h1"):
        Ring(ranks, nbytes=1048576).run_iteration()


def test_iterations_leave_the_servers_running(clock):
    ranks = _ranks(clock)
    Ring(ranks, nbytes=1048576).run_iteration()
    sent = [c for r in ranks for c in r.executor.commands]
    assert not [c for c in sent if "iperf3 -s" in c]
    assert "pkill -9 iperf3 || true" not in sent  # that would kill the servers too


def test_servers_start_once_and_stop_on_every_host(clock):
    ranks = _ranks(clock)
    ring = Ring(ranks, nbytes=1048576)
    ring.start_servers()
    ring.stop_servers()
    for rank in ranks:
        assert len(rank.executor.commands) >= 2  # start + stop
        assert f"iperf3 -s -B {rank.ip} -p 5201 -D" in rank.executor.commands
        assert rank.executor.commands[-1] == "pkill -9 iperf3 || true"


def test_a_ring_needs_two_hosts(clock):
    with pytest.raises(ValueError, match="at least two"):
        Ring(_ranks(clock, n=1), nbytes=1048576)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1G", 1073741824),
        ("512K", 524288),
        ("1000", 1000),
        ("8G", 8 * 1024**3),
        ("250M", 250 * 1024**2),
    ],
)
def test_parse_nbytes(text, expected):
    assert parse_nbytes(text) == expected


@pytest.mark.parametrize("text", ["", "G", "1.5X", "-1G", "1 G", "0"])
def test_parse_nbytes_refuses_what_is_not_a_byte_count(text):
    with pytest.raises(ValueError, match="nbytes"):
        parse_nbytes(text)


def _topology(hosts_per_leaf=2):
    from fabricgym._domain.fabric.deployed import (
        DeployedInterface,
        DeployedNode,
        DeployedTopology,
        DeploymentState,
        ExecutorConfig,
    )
    from fabricgym._domain.fabric.graph import NodeRole

    nodes = []
    for leaf in ("leaf1", "leaf2"):
        for i in range(hosts_per_leaf):
            name = f"{leaf}-h{i}"
            nodes.append(
                DeployedNode(
                    name=name, role=NodeRole.HOST, tier=0, profile="p", kind="linux",
                    nos_version="x", control_address="1.1.1.1", fabric_ip=f"10.{leaf[-1]}.0.{i + 1}",
                    executor=ExecutorConfig(type="docker", container_id=f"c-{name}"),
                    interfaces=[
                        DeployedInterface(
                            name="eth1", ip=f"10.{leaf[-1]}.0.{i + 1}", peer=leaf, peer_port="e"
                        )
                    ],
                )
            )  # fmt: skip
    return DeployedTopology(
        name="t", state=DeploymentState.DEPLOYED, platform="containerlab", nodes=nodes, links=[]
    )


def test_ring_alternates_leaves_so_every_hop_crosses_the_fabric():
    from fabricgym._methodologies.link_failure.collective import ring_hosts

    names = [h.name for h in ring_hosts(_topology())]
    assert names == ["leaf1-h0", "leaf2-h0", "leaf1-h1", "leaf2-h1"]


def test_ring_order_crosses_leaves(monkeypatch):
    topology = _topology()
    executors = {f"c-{n.name}": FakeInteractiveExecutor(n.name) for n in topology.nodes}
    wire_executors(monkeypatch, executors)
    ranks = collective.ring_ranks(topology)
    assert [r.name for r in ranks] == ["leaf1-h0", "leaf2-h0", "leaf1-h1", "leaf2-h1"]
    assert [r.executor for r in ranks] == [executors[f"c-{r.name}"] for r in ranks]
    # The convergence gate pings the same hops the ring sends over.
    assert [r.name for r in ranks] == [h.name for h in collective.ring_hosts(topology)]
