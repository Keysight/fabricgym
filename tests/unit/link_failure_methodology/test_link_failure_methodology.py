"""Sweep driver: failure locations and the per-cycle trial state machine."""

from __future__ import annotations

import time

import pytest

from fabricgym._domain.workloads.flows import FlowResult, Interval, PhaseResult
from fabricgym._methodologies.link_failure.methodology import (
    CycleTrial,
    LinkFailureError,
    Location,
    Params,
    failure_locations,
    impairment_spec,
)

pytestmark = pytest.mark.unit


class FakeRing:
    """``in_flight=None`` is the engine's answer when every flow ended before the delay."""

    def __init__(self, jcts, in_flight=True):
        self.jcts = list(jcts)
        self.in_flight = in_flight
        self.calls = []

    def run_iteration(self, *, inject=None, inject_after_s=0.0):
        self.calls.append({"inject_after_s": inject_after_s, "faulted": inject is not None})
        jct = self.jcts.pop(0)
        flows = [
            FlowResult(
                sender="h1",
                receiver="h2",
                delivered_bytes=7,
                seconds=jct,
                retransmits=2,
                lost_packets=None,
                packets=None,
                intervals=[Interval(0.1, c) for c in [100] * 10 + [0] * 3 + [100] * 10 + [1]],
                sent_bytes=1,
            )
        ]
        if inject is None or self.in_flight is None:
            return PhaseResult(seconds=jct, flows=flows)
        inject_ns = time.time_ns()
        inject()
        return PhaseResult(
            seconds=jct, flows=flows, inject_ns=inject_ns, injected_in_flight=self.in_flight
        )


class FakeHandle:
    def __init__(self, log):
        self.log = log

    def inject(self):
        self.log.append("inject")

    def restore(self):
        self.log.append("restore")


class FakeCtx:
    def __init__(self, repetition, log):
        self.repetition = repetition
        self.impairments = {"fail": FakeHandle(log)}
        self.saved = {}

    def save_artifact(self, name, data):
        self.saved[name] = data


LOC = Location(node="leaf1", interface="eth2", peer="spine1")
PARAMS = Params(cycles=2, steady_per_cycle=2, nbytes="1M", inject_fraction=0.5, min_down_s=0.0)


def _trial(jcts, log, converge=None, in_flight=True):
    return CycleTrial(
        FakeRing(jcts, in_flight),
        PARAMS,
        LOC,
        converge=converge or (lambda: log.append("converge")),
    )


def test_params_validate_their_ranges():
    with pytest.raises(ValueError, match="inject_fraction"):
        Params(inject_fraction=1.2)
    with pytest.raises(ValueError, match="steady_per_cycle"):
        Params(steady_per_cycle=0)


def test_location_label_names_both_ends():
    assert LOC.label == "leaf1:eth2->spine1"


def test_location_slug_is_a_valid_methodology_name():
    import re

    assert LOC.slug == "leaf1-eth2-spine1"
    assert re.fullmatch(r"[a-zA-Z0-9_-]+", f"link-failure-{LOC.slug}")


def test_impairment_spec_is_a_manual_clab_link():
    spec = impairment_spec(LOC)
    assert (spec.name, spec.kind, spec.trigger) == ("fail", "clab-link", None)
    assert spec.target == {"node": "leaf1", "interface": "eth2"}


def test_steady_iterations_never_touch_the_link():
    log = []
    trial = _trial([2.0, 2.2], log)
    m0 = trial(FakeCtx(0, log))
    trial(FakeCtx(1, log))
    assert log == []
    assert m0["jct_seconds"] == 2.0 and m0["is_fault"] == 0


def test_fault_iteration_injects_mid_flight_then_restores_then_converges():
    log = []
    trial = _trial([2.0, 4.0, 3.0], log)
    trial(FakeCtx(0, log))
    trial(FakeCtx(1, log))
    m = trial(FakeCtx(2, log))
    assert log == ["inject", "restore", "converge"]
    assert m["is_fault"] == 1 and m["jct_seconds"] == 3.0
    assert m["stall_s"] == pytest.approx(0.3) and m["retransmits"] == 2


def test_fault_iterations_keep_the_raw_flow_traces_steady_ones_do_not():
    log = []
    trial = _trial([2.0, 4.0, 3.0], log)
    ctxs = [FakeCtx(i, log) for i in range(3)]
    for ctx in ctxs:
        trial(ctx)
    assert "flows-0" not in ctxs[0].saved
    [flow] = ctxs[2].saved["flows-2"]
    assert flow["retransmits"] == 2
    assert flow["intervals"][0] == [0.1, 100]  # [seconds, bytes]
    assert flow["bytes_sent"] == 1  # the sender's count, not the delivered 7


def test_fault_records_carry_their_own_cycles_steady_median():
    log = []
    trial = _trial([2.0, 4.0, 3.0, 9.0, 10.0, 9.5], log)
    for i in range(6):
        trial(FakeCtx(i, log))
    faults = [r for r in trial.records if r.is_fault]
    assert [f.cycle_steady_median_s for f in faults] == [3.0, 9.5]  # median(2,4), median(9,10)


def test_inject_delay_is_a_fraction_of_the_median_steady_jct():
    log = []
    trial = _trial([2.0, 4.0, 3.0], log)
    trial(FakeCtx(0, log))
    trial(FakeCtx(1, log))
    trial(FakeCtx(2, log))
    assert trial._ring.calls[-1]["inject_after_s"] == pytest.approx(0.5 * 3.0)  # median(2, 4)


def test_a_link_down_for_too_short_a_window_is_an_error_not_a_measurement():
    log = []
    ring = FakeRing([2.0, 2.0, 1.0])
    trial = CycleTrial(
        ring,
        Params(cycles=2, steady_per_cycle=2, nbytes="1M", min_down_s=60.0),
        LOC,
        converge=lambda: log.append("converge"),
    )
    trial(FakeCtx(0, log))
    trial(FakeCtx(1, log))
    with pytest.raises(LinkFailureError, match="down for only"):
        trial(FakeCtx(2, log))
    assert "restore" in log


def test_params_validate_min_down():
    with pytest.raises(ValueError, match="min_down_s"):
        Params(min_down_s=-1)


def test_a_fault_that_missed_the_iteration_is_an_error_and_still_restores():
    log = []
    trial = _trial([2.0, 2.0, 1.0], log, in_flight=False)
    trial(FakeCtx(0, log))
    trial(FakeCtx(1, log))
    with pytest.raises(LinkFailureError, match="after the iteration ended"):
        trial(FakeCtx(2, log))
    assert "restore" in log


def test_a_fault_the_engine_never_fired_is_the_same_error_and_still_restores():
    log = []
    trial = _trial([2.0, 2.0, 1.0], log, in_flight=None)
    trial(FakeCtx(0, log))
    trial(FakeCtx(1, log))
    with pytest.raises(LinkFailureError, match="after the iteration ended"):
        trial(FakeCtx(2, log))
    assert log == ["restore"]  # never injected, restored anyway, never converged


def test_retransmits_sum_skips_flows_that_report_none():
    log = []
    trial = _trial([2.0], log)
    result = PhaseResult(
        seconds=2.0,
        flows=[
            FlowResult("h1", "h2", 1, 2.0, None, 0, 10, [Interval(0.1, 1)]),
            FlowResult("h2", "h1", 1, 2.0, 5, None, None, [Interval(0.1, 1)]),
        ],
    )
    assert trial._record(result, 0, 0, is_fault=False).retransmits == 5


def test_the_last_trial_saves_the_summary():
    log = []
    jcts = [2.0, 2.1, 2.5, 2.0, 2.1, 2.05]
    trial = _trial(jcts, log)
    ctxs = [FakeCtx(i, log) for i in range(6)]
    for ctx in ctxs:
        trial(ctx)
    assert "summary" in ctxs[-1].saved
    assert "summary" not in ctxs[0].saved
    assert ctxs[-1].saved["summary"]["location"] == "leaf1:eth2->spine1"
    assert ctxs[0].saved["iteration-0"]["is_fault"] is False


def _fabric():
    from fabricgym._domain.fabric.deployed import (
        DeployedInterface,
        DeployedNode,
        DeployedTopology,
        DeploymentState,
        ExecutorConfig,
    )
    from fabricgym._domain.fabric.graph import NodeRole

    def node(name, role, ifaces):
        return DeployedNode(
            name=name, role=role, tier=0, profile="p", kind="linux", nos_version="x",
            control_address="1.1.1.1", executor=ExecutorConfig(type="docker", container_id=f"c-{name}"),
            interfaces=[DeployedInterface(name=i, peer=p, peer_port="x") for i, p in ifaces],
        )  # fmt: skip

    nodes = [
        node("h1", NodeRole.HOST, [("eth1", "leaf1")]),
        node("h2", NodeRole.HOST, [("eth1", "leaf2")]),
        node("spine1", NodeRole.SPINE, [("eth1", "leaf1"), ("eth2", "leaf2")]),
        node("leaf1", NodeRole.LEAF, [("eth1", "h1"), ("eth2", "spine1")]),
        node("leaf2", NodeRole.LEAF, [("eth1", "h2"), ("eth2", "spine1")]),
    ]
    return DeployedTopology(
        name="t", state=DeploymentState.DEPLOYED, platform="containerlab", nodes=nodes, links=[]
    )


def test_failure_locations_are_each_leaf_spine_link_once_from_the_leaf_side():
    locs = failure_locations(_fabric())
    assert [(loc.node, loc.interface, loc.peer) for loc in locs] == [
        ("leaf1", "eth2", "spine1"),
        ("leaf2", "eth2", "spine1"),
    ]
