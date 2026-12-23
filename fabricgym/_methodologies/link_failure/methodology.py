"""The sweep: one ``trials.run`` per failure location.

A run's repetitions are cycles of ``steady_per_cycle + 1`` trials: the
steady iterations build the baseline, then one failure iteration takes the
link down part-way through the collective. The fault is a *manual*
``clab-link`` impairment fired from inside the trial, which is what lets it
land in a known iteration. See docs/site/contributing/design/link-failure.md.
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.impairments.spec import ImpairmentSpec
from fabricgym._domain.workloads.flows import FlowResult, PhaseResult
from fabricgym._methodologies.link_failure.analysis import IterationRecord, stall_seconds, summarize
from fabricgym._methodologies.link_failure.collective import (
    DockerRunner,
    Ring,
    Runner,
    parse_nbytes,
    ring_hosts,
    ring_ranks,
)
from fabricgym._methodologies.link_failure.convergence import routers, wait_converged

IMPAIRMENT_NAME = "fail"
TAGS = {"transport": "tcp-iperf3", "fabric_nos": "linux-bird"}
"""Stamped on every run so a virtual result cannot be mistaken for a RoCE one."""


class LinkFailureError(RuntimeError):
    """Link failure cannot produce a meaningful measurement."""


@dataclass(frozen=True)
class Params:
    cycles: int = 20
    steady_per_cycle: int = 5
    nbytes: str = "8G"
    inject_fraction: float = 0.5
    converge_timeout_s: float = 90.0
    min_down_s: float = 1.0
    """Shortest link-down window worth measuring; a shorter one fails the run.

    The link stays down for the rest of the failure iteration, so this is a floor on
    iteration length: a sub-second window ends before the fabric has finished
    rerouting and would read as a resilient fabric.
    """

    def __post_init__(self) -> None:
        if self.cycles < 1:
            raise ValueError("cycles must be at least 1")
        if self.steady_per_cycle < 1:
            raise ValueError("steady_per_cycle must be at least 1 (the baseline needs iterations)")
        if not 0.0 < self.inject_fraction < 1.0:
            raise ValueError("inject_fraction must be between 0 and 1, exclusive")
        if self.min_down_s < 0:
            raise ValueError("min_down_s must not be negative")

    @property
    def cycle_len(self) -> int:
        return self.steady_per_cycle + 1

    @property
    def repetitions(self) -> int:
        return self.cycles * self.cycle_len


@dataclass(frozen=True)
class Location:
    node: str
    interface: str
    peer: str

    @property
    def label(self) -> str:
        return f"{self.node}:{self.interface}->{self.peer}"

    @property
    def slug(self) -> str:
        """Label safe for run and methodology names (``[a-zA-Z0-9_-]+``)."""
        return f"{self.node}-{self.interface}-{self.peer}"


def failure_locations(topology: DeployedTopology) -> list[Location]:
    """Every leaf-spine link once, named from the leaf's side."""
    roles = {n.name: n.role for n in topology.nodes}
    return [
        Location(leaf.name, iface.name, iface.peer)
        for leaf in sorted(
            (n for n in topology.nodes if n.role == NodeRole.LEAF), key=lambda n: n.name
        )
        for iface in sorted(leaf.interfaces, key=lambda i: i.name)
        if roles[iface.peer] == NodeRole.SPINE
    ]


def impairment_spec(location: Location) -> ImpairmentSpec:
    return ImpairmentSpec(
        name=IMPAIRMENT_NAME,
        kind="clab-link",
        target={"node": location.node, "interface": location.interface},
    )


def _flow_dict(flow: FlowResult) -> dict[str, Any]:
    return {
        "intervals": [[i.seconds, i.nbytes] for i in flow.intervals],
        "retransmits": flow.retransmits,
        "bytes_sent": flow.sent_bytes,
    }


class CycleTrial:
    """The trial callable: steady iterations, then one failure iteration, repeating."""

    def __init__(
        self, ring: Ring, params: Params, location: Location, *, converge: Callable[[], None]
    ) -> None:
        self._ring = ring
        self._params = params
        self._location = location
        self._converge = converge
        self._steady_jcts: list[float] = []
        self._cycle_steady: list[float] = []
        self.records: list[IterationRecord] = []

    def __call__(self, ctx: Any) -> dict[str, float]:
        p = self._params
        cycle, index = divmod(ctx.repetition, p.cycle_len)
        is_fault = index == p.steady_per_cycle
        if index == 0:
            self._cycle_steady = []
        if is_fault:
            record, result = self._fault_iteration(ctx, cycle, index)
            # The raw traces are what a stall is read from when the summary
            # looks wrong; steady iterations would only add bulk.
            ctx.save_artifact(f"flows-{ctx.repetition}", [_flow_dict(f) for f in result.flows])
        else:
            result = self._ring.run_iteration()
            self._steady_jcts.append(result.seconds)
            self._cycle_steady.append(result.seconds)
            record = self._record(result, cycle, index, is_fault=False)
        self.records.append(record)
        ctx.save_artifact(f"iteration-{ctx.repetition}", record.to_dict())
        if ctx.repetition == p.repetitions - 1:
            ctx.save_artifact("summary", summarize(self.records))
        metrics: dict[str, float] = {
            "jct_seconds": record.jct_s,
            "stall_s": record.stall_s,
            "retransmits": record.retransmits,
            "is_fault": int(record.is_fault),
        }
        if record.inject_delay_s is not None:
            metrics["inject_delay_s"] = record.inject_delay_s
        return metrics

    def _record(
        self, result: PhaseResult, cycle: int, index: int, *, is_fault: bool, **extra: Any
    ) -> IterationRecord:
        return IterationRecord(
            location=self._location.label,
            cycle=cycle,
            index=index,
            is_fault=is_fault,
            jct_s=result.seconds,
            stall_s=stall_seconds([f.intervals for f in result.flows]),
            retransmits=sum(f.retransmits or 0 for f in result.flows),
            **extra,
        )

    def _fault_iteration(
        self, ctx: Any, cycle: int, index: int
    ) -> tuple[IterationRecord, PhaseResult]:
        handle = ctx.impairments[IMPAIRMENT_NAME]
        delay = self._params.inject_fraction * statistics.median(self._steady_jcts)
        try:
            result = self._ring.run_iteration(inject=handle.inject, inject_after_s=delay)
        finally:
            # The link comes back whatever happened: a failed collective must not
            # leave the fabric degraded for the next cycle (the session restores
            # again at close, but that is the backstop, not the plan).
            handle.restore()
        t_restore_ns = time.time_ns()
        # False: the fault fired after every flow had ended. None: the engine
        # never fired it, because every flow ended before the delay.
        if not result.injected_in_flight:
            raise LinkFailureError(
                f"{self._location.label}: the fault landed {delay:.2f} s in, after the iteration "
                "ended; raise nbytes so an iteration outlasts the inject delay"
            )
        down_s = (t_restore_ns - (result.inject_ns or t_restore_ns)) / 1e9
        if down_s < self._params.min_down_s:
            raise LinkFailureError(
                f"{self._location.label}: the link was down for only {down_s:.2f} s "
                f"(min_down_s={self._params.min_down_s:g}); raise nbytes so the failure "
                "iteration lasts long enough for the fabric to finish rerouting"
            )
        self._converge()
        record = self._record(
            result,
            cycle,
            index,
            is_fault=True,
            inject_delay_s=delay,
            t_inject_ns=result.inject_ns,
            t_restore_ns=t_restore_ns,
            down_s=down_s,
            cycle_steady_median_s=statistics.median(self._cycle_steady),
        )
        return record, result


def run_location(
    topology: DeployedTopology,
    location: Location,
    params: Params,
    *,
    runner: Runner | None = None,
    storage: Any = None,
    lab_dir: Any = None,
    run_trials: Callable[..., Any] | None = None,
) -> Any:
    """Run every cycle for one failure location; returns the ``TrialRunResult``.

    ``run_trials`` is the methodology step's ``StepContext.run_trials``, which fills
    in the topology, the results store, the step's tags and the lab directory; it
    is then used instead of ``trials.run``, and ``storage`` and ``lab_dir`` are not
    passed. Without it the run goes through ``trials.run`` with ``storage``.
    """
    runner = runner or DockerRunner()
    hosts = ring_hosts(topology)  # for the convergence gate's ring pings
    ring = Ring(ring_ranks(topology), nbytes=parse_nbytes(params.nbytes))
    fabric_routers = routers(topology)

    def converge() -> None:
        wait_converged(fabric_routers, hosts, runner, timeout_s=params.converge_timeout_s)

    converge()  # never start a location on a fabric the last one left degraded
    trial = CycleTrial(ring, params, location, converge=converge)
    ring.start_servers()
    run: dict[str, Any] = {
        "name": f"link-failure-{location.slug}",
        "repetitions": params.repetitions,
        "tags": {**TAGS, "failure_location": location.label},
        "workload_params": {
            "cycles": params.cycles,
            "steady_per_cycle": params.steady_per_cycle,
            "nbytes": params.nbytes,
            "inject_fraction": params.inject_fraction,
            "min_down_s": params.min_down_s,
        },
        "impairments": [impairment_spec(location)],
    }
    try:
        if run_trials is not None:
            return run_trials(trial, **run)
        from fabricgym._application.trials import run_trials as trials_run

        return trials_run(trial, topology=topology, storage=storage, lab_dir=lab_dir, **run)
    finally:
        ring.stop_servers()


def run_sweep(
    topology: DeployedTopology,
    params: Params,
    *,
    locations: list[Location] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """One run per location; returns each location's run result by label."""
    results: dict[str, Any] = {}
    for location in locations or failure_locations(topology):
        results[location.label] = run_location(topology, location, params, **kwargs)
    return results
