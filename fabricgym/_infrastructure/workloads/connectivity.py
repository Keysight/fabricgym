"""The ``connectivity`` workload: a short iperf3 flow between every ordered pair of hosts.

Shows which pairs can reach each other and at what speed. Servers start once
for the whole run; pairs then run one at a time for two seconds on a single
stream. A pair that reaches at least half the topology's measured bandwidth is
``at-speed``, a slower one ``slow`` (reported, not failed), and one iperf3
cannot connect to within ``CONNECT_TIMEOUT_MS`` ``unreachable``, which fails
the run after the per-flow table is written. Any other failed pair also fails
the run, after the table of the pairs that ran before it is written.
``fabricgym smoke`` runs this workload.
"""

from __future__ import annotations

import dataclasses
import time
from collections import defaultdict
from pathlib import Path

import structlog

from fabricgym._application.exceptions import WorkloadError
from fabricgym._application.rank_builder import create_ranks
from fabricgym._application.traffic_patterns import Pattern, PatternError, host_leaves, plan
from fabricgym._application.traffic_results import (
    FLOWS_ARTIFACT,
    Rep,
    to_metrics,
    write_flow_table,
)
from fabricgym._domain.fabric.credentials import CredentialStore
from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._domain.results import WorkloadMetrics
from fabricgym._domain.workload import Workload
from fabricgym._domain.workloads.flows import FlowResult, PhaseResult
from fabricgym._domain.workloads.registry import (
    Drive,
    ParamOverride,
    WorkloadCapability,
    WorkloadCategory,
    WorkloadDefinition,
)
from fabricgym._infrastructure.workloads.coordinator import RankCoordinator
from fabricgym._infrastructure.workloads.flows import (
    SERVER_SETTLE_S,
    FlowError,
    FlowSpec,
    run_phase,
    start_servers,
    stop_iperf3,
)
from fabricgym._infrastructure.workloads.traffic import BASE_PORT, FLOWS_FILE, check_iperf3

logger = structlog.get_logger(__name__)

AT_SPEED_FRACTION = 0.5
"""A pair at or above this fraction of the measured bandwidth is ``at-speed``."""
PAIR_SECONDS = 2
CONNECT_TIMEOUT_MS = 3000
"""iperf3 ``--connect-timeout``: a pair that has not connected by then is ``unreachable``."""


def _status(gbps: float, measured_gbps: float | None) -> str:
    if not measured_gbps:
        return "unjudged"
    return "at-speed" if gbps >= AT_SPEED_FRACTION * measured_gbps else "slow"


def _unreachable(spec: FlowSpec) -> FlowResult:
    return FlowResult(
        sender=spec.sender.name,
        receiver=spec.receiver.name,
        delivered_bytes=0,
        seconds=0.0,
        retransmits=None,
        lost_packets=None,
        packets=None,
        intervals=[],
        status="unreachable",
    )


class ConnectivityRunner:
    """Check every ordered pair of a deployed topology's hosts, one pair at a time.

    With ``artifacts_dir`` the per-pair table is written there as
    ``flows.csv`` and declared as the ``flows`` artifact; without one no table
    is written.
    """

    def __init__(
        self,
        *,
        credential_store: CredentialStore | None = None,
        artifacts_dir: Path | None = None,
    ) -> None:
        self.credential_store = credential_store
        self.artifacts_dir = artifacts_dir

    def run(self, workload: Workload, topology: DeployedTopology) -> WorkloadMetrics:
        """Run ``workload.repetitions`` passes over every ordered pair.

        Raises:
            WorkloadError: Fewer than two hosts, iperf3 missing or too old on a
                host, any unreachable pair (all are named, after the table is
                written), or any other failed flow (after the table of the pairs
                that ran is written).
            ValueError: A host has no fabric interface or address (from
                ``create_ranks``).
        """
        ranks = create_ranks(topology, credential_store=self.credential_store)
        by_name = {rank.name: rank for rank in ranks}
        try:
            pairs = [
                pair
                for phase in plan(Pattern.PAIRS, list(by_name), host_leaves(topology)).phases
                for pair in phase
            ]
        except PatternError as exc:
            raise WorkloadError(str(exc)) from exc
        check_iperf3(RankCoordinator(ranks))

        into: defaultdict[str, int] = defaultdict(int)
        specs = []
        for sender, receiver in pairs:
            specs.append(
                FlowSpec(
                    sender=by_name[sender],
                    receiver=by_name[receiver],
                    port=BASE_PORT + into[receiver],
                    duration_s=PAIR_SECONDS,
                    streams=1,
                    connect_timeout_ms=CONNECT_TIMEOUT_MS,
                )
            )
            into[receiver] += 1

        logger.info("connectivity_starting", hosts=len(ranks), pairs=len(specs))
        measured = topology.measured_bandwidth_gbps
        started = time.monotonic()
        reps: list[Rep] = []
        refused: list[str] = []
        try:
            start_servers(specs)
            time.sleep(SERVER_SETTLE_S)
            for index in range(1, workload.repetitions + 1):
                phases: list[PhaseResult] = []
                # Appended before it fills, so a pair failing mid-pass still
                # leaves the pairs before it in the table.
                reps.append(Rep(index=index, size_mb=None, phases=phases))
                for spec in specs:
                    try:
                        phase = run_phase([spec], manage_servers=False)
                    except FlowError as exc:
                        if not exc.unreachable:
                            raise
                        refused.append(spec.pair)
                        phases.append(PhaseResult(seconds=0.0, flows=[_unreachable(spec)]))
                        continue
                    judged = [
                        dataclasses.replace(f, status=_status(f.gbps, measured))
                        for f in phase.flows
                    ]
                    phases.append(dataclasses.replace(phase, flows=judged))
        finally:
            stop_iperf3([spec.sender for spec in specs] + [spec.receiver for spec in specs])
            # Every exit after a pair ran: what completed plus what was unreachable.
            if self.artifacts_dir is not None and any(rep.phases for rep in reps):
                write_flow_table(reps, self.artifacts_dir / FLOWS_FILE)
        wall_seconds = time.monotonic() - started

        if refused:
            unique = list(dict.fromkeys(refused))
            raise WorkloadError(
                f"{len(unique)} of {len(specs)} pairs unreachable: {', '.join(unique)}"
            )
        try:
            metrics = to_metrics(
                Pattern.PAIRS, reps, measured_gbps=measured, wall_seconds=wall_seconds
            )
        except ValueError as exc:
            raise WorkloadError(f"connectivity: {exc}") from exc
        if self.artifacts_dir is None:
            return metrics
        return metrics.model_copy(
            update={"artifacts": {FLOWS_ARTIFACT.slug: f"artifacts/{FLOWS_FILE}"}}
        )


workload_definition = WorkloadDefinition(
    vendor="fabricgym",
    name="connectivity",
    description="A short iperf3 flow between every ordered pair of hosts: who can reach whom, "
    "and at what speed",
    provides=[WorkloadCapability(category=WorkloadCategory.BANDWIDTH)],
    params=[],
    runner_factory=lambda ctx: ConnectivityRunner(
        credential_store=ctx.credential_store,
        artifacts_dir=ctx.artifacts_dir,
    ),
    requires_topology=True,
    min_endpoints=2,
    shared_overrides={"message_sizes": ParamOverride(hidden=True)},
    smoke={"repetitions": 1},
    artifacts=[FLOWS_ARTIFACT],
    drives=(Drive("linux-host"),),
)
