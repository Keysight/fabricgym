"""Convergence gate between cycles: BGP sessions Established and the ring reachable."""

from __future__ import annotations

import pytest

from fabricgym._methodologies.link_failure.collective import RingHost
from fabricgym._methodologies.link_failure.convergence import (
    ConvergenceError,
    Router,
    expected_sessions,
    wait_converged,
)

pytestmark = pytest.mark.unit

BIRD_OK = "Name  Proto  Table  State  Since  Info\nbgp1  BGP  ---  up  10:00  Established\nbgp2  BGP  ---  up  10:00  Established\n"
BIRD_ONE_DOWN = "bgp1  BGP  ---  up  10:00  Established\nbgp2  BGP  ---  start  10:00  Active\n"

ROUTERS = [Router("leaf1", "cl1", 2), Router("spine1", "cs1", 2)]
HOSTS = [RingHost("h0", "c0", "10.0.0.1"), RingHost("h1", "c1", "10.0.0.2")]


class ScriptedRunner:
    def __init__(self, bird, ping_rc=0):
        self.bird = list(bird)  # one entry per poll round, last one repeats
        self.ping_rc = ping_rc
        self.calls = []

    def exec(self, container, cmd, timeout=30.0):
        self.calls.append((container, cmd))
        if cmd[0] == "birdc":
            out = self.bird.pop(0) if len(self.bird) > 1 else self.bird[0]
            return 0, out, ""
        if cmd[0] == "ping":
            return self.ping_rc, "", ""
        raise AssertionError(cmd)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.now += s


def _wait(runner, timeout=10.0):
    clock = FakeClock()
    wait_converged(ROUTERS, HOSTS, runner, timeout_s=timeout, interval_s=1.0,
                   clock=clock, sleep=clock.sleep)  # fmt: skip
    return clock


def test_converged_fabric_returns_immediately():
    clock = _wait(ScriptedRunner([BIRD_OK]))
    assert clock.now == 0.0


def test_waits_through_a_session_that_is_still_coming_back():
    # The script advances per birdc call and a round polls both routers: two bad rounds.
    clock = _wait(ScriptedRunner([BIRD_ONE_DOWN] * 4 + [BIRD_OK]))
    assert clock.now == 2.0


def test_timeout_names_the_router_that_never_converged():
    with pytest.raises(ConvergenceError, match="leaf1: 1/2 Established"):
        _wait(ScriptedRunner([BIRD_ONE_DOWN]), timeout=3.0)


def test_unreachable_ring_neighbour_is_not_converged():
    with pytest.raises(ConvergenceError, match="h0 -> 10.0.0.2"):
        _wait(ScriptedRunner([BIRD_OK], ping_rc=1), timeout=2.0)


def test_each_host_pings_the_next_and_wraps():
    runner = ScriptedRunner([BIRD_OK])
    _wait(runner)
    pings = {c: cmd[-1] for c, cmd in runner.calls if cmd[0] == "ping"}
    assert pings == {"c0": "10.0.0.2", "c1": "10.0.0.1"}


def test_expected_sessions_counts_router_neighbours_only():
    from fabricgym._domain.fabric.deployed import DeployedInterface, DeployedNode, ExecutorConfig
    from fabricgym._domain.fabric.graph import NodeRole

    def iface(name, peer):
        return DeployedInterface(name=name, peer=peer, peer_port="x")

    node = DeployedNode(
        name="leaf1", role=NodeRole.LEAF, tier=1, profile="p", kind="linux", nos_version="x",
        control_address="1.1.1.1", executor=ExecutorConfig(type="docker", container_id="cl1"),
        interfaces=[iface("eth1", "h0"), iface("eth2", "spine1"), iface("eth3", "spine2")],
    )  # fmt: skip
    roles = {"h0": NodeRole.HOST, "spine1": NodeRole.SPINE, "spine2": NodeRole.SPINE}
    assert expected_sessions(node, roles) == 2
