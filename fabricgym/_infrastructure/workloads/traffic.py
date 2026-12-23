"""The ``traffic`` workload: one of five iperf3 patterns, run on the flow engine.

``traffic --pattern <name>`` plans the pattern's phases over the topology's
hosts (``_application/traffic_patterns.py``), runs each phase's flows
concurrently (``flows.run_phase``), and shapes what they delivered into
``WorkloadMetrics`` (``_application/traffic_results.py``). Any failed flow
fails the run. The ``iperf3`` workload is this runner fixed to ``pairs``.
"""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import structlog

from fabricgym._application.exceptions import WorkloadError
from fabricgym._application.rank_builder import create_ranks
from fabricgym._application.traffic_patterns import (
    TIMED,
    Pattern,
    PatternError,
    host_leaves,
    plan,
)
from fabricgym._application.traffic_results import (
    FLOWS_ARTIFACT,
    Rep,
    to_metrics,
    write_flow_table,
)
from fabricgym._domain.fabric.credentials import CredentialStore
from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._domain.results import WorkloadMetrics
from fabricgym._domain.workload import Workload, get_plugin_params
from fabricgym._domain.workloads.registry import (
    Drive,
    ParamOverride,
    WorkloadCapability,
    WorkloadCategory,
    WorkloadDefinition,
    WorkloadParam,
)
from fabricgym._infrastructure.workloads.coordinator import RankCoordinator, RankInfo
from fabricgym._infrastructure.workloads.executor import ExecutionError
from fabricgym._infrastructure.workloads.flows import FlowSpec, run_phase
from fabricgym._infrastructure.workloads.iperf3_utils import (
    ensure_iperf3_installed,
    require_iperf3_version,
)

logger = structlog.get_logger(__name__)

BASE_PORT = 5201
FLOWS_FILE = "flows.csv"
DEFAULT_DURATION_S = 10
"""Seconds each flow of a timed pattern runs when ``--duration`` is not given."""
_FIXED_BYTES = " and ".join(p.value for p in Pattern if p not in TIMED)
_TIMED_NAMES = [p.value for p in Pattern if p in TIMED]
_TIMED = ", ".join(_TIMED_NAMES[:-1]) + " and " + _TIMED_NAMES[-1]


def _parse_sizes(text: str) -> list[float]:
    """``"4,4,1"`` -> ``[1.0, 4.0]``: MB per flow, de-duplicated and sorted."""
    try:
        sizes = {float(part) for part in text.split(",") if part.strip()}
    except ValueError as exc:
        raise WorkloadError(f"--sizes takes comma-separated MB per flow, got {text!r}") from exc
    if not sizes or any(size <= 0 for size in sizes):
        raise WorkloadError(f"--sizes takes positive MB per flow, got {text!r}")
    return sorted(sizes)


def check_iperf3(coordinator: RankCoordinator) -> None:
    """Refuse hosts without iperf3 3.16 or newer, naming the host and what it found."""
    # Executors raise on a non-zero exit, so a missing iperf3 surfaces from
    # ensure's `which` as ExecutionError; the version check that follows
    # names the host and what it found.
    try:
        ensure_iperf3_installed(coordinator)
    except ExecutionError as exc:
        logger.debug("iperf3_install_check_failed", error=str(exc))
    require_iperf3_version(coordinator)


class TrafficRunner:
    """Run one traffic pattern over a deployed topology's hosts.

    ``qualified_name`` names where the params live in ``Workload.extra``,
    the pattern among them (``pairs`` when absent). With ``artifacts_dir`` the per-flow table is written
    there as ``flows.csv`` and declared as the ``flows`` artifact; without
    one (programmatic use, trials) no table is written.
    """

    def __init__(
        self,
        qualified_name: str,
        *,
        credential_store: CredentialStore | None = None,
        artifacts_dir: Path | None = None,
    ) -> None:
        self.qualified_name = qualified_name
        self.credential_store = credential_store
        self.artifacts_dir = artifacts_dir

    def run(self, workload: Workload, topology: DeployedTopology) -> WorkloadMetrics:
        """Run the pattern for every size and repetition; any failed flow fails the run.

        Raises:
            WorkloadError: Bad params, a pattern the hosts cannot carry, iperf3
                missing or too old on a host, or any failed flow.
            ValueError: A host has no fabric interface or address (from
                ``create_ranks``).
        """
        params = get_plugin_params(workload, self.qualified_name)
        pattern = self._pattern(params)
        duration = self._duration(pattern, params.get("duration"))
        parallel = int(params.get("parallel", 4))
        if duration < 1 or parallel < 1:
            raise WorkloadError(
                f"--duration and --parallel must be at least 1, got {duration} and {parallel}"
            )
        sizes = self._sizes(pattern, params.get("sizes"))
        rate = self._udp_rate(params)

        ranks = create_ranks(topology, credential_store=self.credential_store)
        by_name = {rank.name: rank for rank in ranks}
        try:
            the_plan = plan(pattern, list(by_name), host_leaves(topology))
        except PatternError as exc:
            raise WorkloadError(str(exc)) from exc

        busy = {name for phase in the_plan.phases for pair in phase for name in pair}
        check_iperf3(RankCoordinator([r for r in ranks if r.name in busy]))

        logger.info(
            "traffic_workload_starting",
            pattern=pattern.value,
            hosts=len(ranks),
            phases=len(the_plan.phases),
            repetitions=workload.repetitions,
        )
        started = time.monotonic()
        reps: list[Rep] = []
        for size in sizes:
            for index in range(1, workload.repetitions + 1):
                phases = [
                    run_phase(
                        self._specs(phase, by_name, duration, parallel, size, rate),
                    )
                    for phase in the_plan.phases
                ]
                reps.append(Rep(index=index, size_mb=size, phases=phases))
        wall_seconds = time.monotonic() - started

        try:
            metrics = to_metrics(
                pattern,
                reps,
                measured_gbps=topology.measured_bandwidth_gbps,
                wall_seconds=wall_seconds,
            )
        except ValueError as exc:
            raise WorkloadError(f"traffic {pattern.value}: {exc}") from exc

        if self.artifacts_dir is None:
            logger.debug("traffic_flow_table_skipped", reason="no artifacts_dir")
            return metrics
        write_flow_table(reps, self.artifacts_dir / FLOWS_FILE, idle=the_plan.idle)
        return metrics.model_copy(
            update={"artifacts": {FLOWS_ARTIFACT.slug: f"artifacts/{FLOWS_FILE}"}}
        )

    @staticmethod
    def _pattern(params: dict[str, Any]) -> Pattern:
        name = params.get("pattern") or Pattern.PAIRS.value
        try:
            return Pattern(name)
        except ValueError as exc:
            choices = ", ".join(p.value for p in Pattern)
            raise WorkloadError(f"unknown traffic pattern {name!r}; choose {choices}") from exc

    @staticmethod
    def _duration(pattern: Pattern, value: Any) -> int:
        """Seconds per flow for a timed pattern; a fixed-bytes pattern refuses ``--duration``."""
        if pattern in TIMED:
            return DEFAULT_DURATION_S if value is None else int(value)
        if value is not None:
            raise WorkloadError(
                f"--duration applies to {_TIMED} only; pattern {pattern.value} "
                "moves a fixed number of bytes per flow (--sizes)"
            )
        return DEFAULT_DURATION_S  # unused: every flow of this pattern is sized

    @staticmethod
    def _sizes(pattern: Pattern, text: str | None) -> Sequence[float | None]:
        if pattern in TIMED:
            if text is not None:
                raise WorkloadError(
                    f"--sizes applies to {_FIXED_BYTES} only; pattern {pattern.value} "
                    "runs for --duration"
                )
            return [None]
        if text is None:
            raise WorkloadError(
                f"pattern {pattern.value} moves a fixed number of bytes per flow; "
                "pass --sizes (comma-separated MB per flow)"
            )
        return _parse_sizes(text)

    @staticmethod
    def _udp_rate(params: dict[str, Any]) -> float | None:
        udp = bool(params.get("udp"))
        rate = params.get("rate")
        if not udp:
            if rate is not None:
                raise WorkloadError("--rate applies to --udp only")
            return None
        if rate is None or float(rate) <= 0:
            raise WorkloadError("--udp needs --rate, the Gbit/s each sender offers")
        return float(rate)

    @staticmethod
    def _specs(
        phase: Sequence[tuple[str, str]],
        by_name: dict[str, RankInfo],
        duration: int,
        parallel: int,
        size_mb: float | None,
        rate: float | None,
    ) -> list[FlowSpec]:
        """One spec per pair; each receiver's k-th flow listens on ``BASE_PORT + k``.

        ``rate`` is per sender: a sender with k flows in the phase gives each
        ``rate / k`` (the engine then splits that over the streams).
        """
        flows_from: defaultdict[str, int] = defaultdict(int)
        for sender, _receiver in phase:
            flows_from[sender] += 1
        into: defaultdict[str, int] = defaultdict(int)
        specs = []
        for sender, receiver in phase:
            port = BASE_PORT + into[receiver]
            into[receiver] += 1
            try:
                specs.append(
                    FlowSpec(
                        sender=by_name[sender],
                        receiver=by_name[receiver],
                        port=port,
                        duration_s=duration if size_mb is None else None,
                        nbytes=None if size_mb is None else int(size_mb * 1024 * 1024),
                        streams=parallel,
                        udp_rate_gbps=None if rate is None else rate / flows_from[sender],
                    )
                )
            except ValueError as exc:
                raise WorkloadError(f"flow {sender} -> {receiver}: {exc}") from exc
        return specs


workload_definition = WorkloadDefinition(
    vendor="fabricgym",
    name="traffic",
    description="iperf3 traffic in one of five patterns: pairs, bisection, incast, ring, all-to-all",
    provides=[
        WorkloadCapability(category=WorkloadCategory.BANDWIDTH),
        WorkloadCapability(category=WorkloadCategory.INCAST),
        WorkloadCapability(category=WorkloadCategory.BISECTION),
    ],
    params=[
        WorkloadParam(
            name="pattern",
            type=str,
            default=Pattern.PAIRS.value,
            help=(
                "Who sends to whom: pairs (every ordered pair, one at a time), bisection "
                "(one half of the leaves to the other, at once), incast (every host to one), "
                "ring (each host to the next, at once) or all-to-all (every pair at once)"
            ),
            choices=[p.value for p in Pattern],
        ),
        WorkloadParam(
            name="duration",
            type=int,
            default=None,
            help=(
                f"Seconds each flow runs (default {DEFAULT_DURATION_S}); pairs, bisection "
                f"and incast only, {_FIXED_BYTES} take --sizes"
            ),
        ),
        WorkloadParam(
            name="parallel",
            type=int,
            default=4,
            help="Parallel streams per flow (iperf3 -P)",
        ),
        WorkloadParam(
            name="sizes",
            type=str,
            default=None,
            help=f"Comma-separated MB each flow moves ({_FIXED_BYTES} only; required there)",
        ),
        WorkloadParam(
            name="udp",
            type=bool,
            default=False,
            help="Send UDP instead of TCP; needs --rate",
        ),
        WorkloadParam(
            name="rate",
            type=float,
            default=None,
            help=(
                "Gbit/s each sender offers in total, UDP only; split across the "
                "sender's concurrent flows and streams"
            ),
        ),
    ],
    runner_factory=lambda ctx: TrafficRunner(
        "fabricgym.traffic",
        credential_store=ctx.credential_store,
        artifacts_dir=ctx.artifacts_dir,
    ),
    requires_topology=True,
    min_endpoints=2,
    shared_overrides={"message_sizes": ParamOverride(hidden=True)},
    artifacts=[FLOWS_ARTIFACT],
    drives=(Drive("linux-host"),),
    smoke={"duration": 5},
)
