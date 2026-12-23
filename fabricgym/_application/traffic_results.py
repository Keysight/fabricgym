"""Traffic results: per-flow measurements to ``WorkloadMetrics``, sweep rows and a CSV.

Only delivered numbers are reported. The headline is a mean per pair for
``pairs``, a sum of concurrent flows for ``bisection`` and ``incast``, and
total bytes over phase time for the fixed-bytes patterns (``ring``,
``all-to-all``), where flows finish at different times.
"""

from __future__ import annotations

import csv
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from statistics import fmean

from fabricgym._application.traffic_patterns import TIMED, Pattern
from fabricgym._domain.results import WorkloadMetrics
from fabricgym._domain.workloads.flows import FlowResult, PhaseResult
from fabricgym._domain.workloads.registry import ArtifactSpec

FLOWS_ARTIFACT = ArtifactSpec(slug="flows", name="Per-flow results", show_in_results_show=True)

_UTILISATION_PATTERNS = frozenset({Pattern.PAIRS, Pattern.INCAST})
"""Patterns whose headline is comparable to one measured single-flow bandwidth."""

_COLUMNS = [
    "sender",
    "receiver",
    "rep",
    "size_mb",
    "bytes",
    "seconds",
    "gbps",
    "retransmits",
    "lost_packets",
    "status",
]


@dataclass(frozen=True)
class Rep:
    """One repetition of a pattern: its phases, and the message size it moved."""

    index: int
    size_mb: float | None
    phases: list[PhaseResult]


def _flows(rep: Rep) -> list[FlowResult]:
    return [f for phase in rep.phases for f in phase.flows]


def _validate(reps: Sequence[Rep]) -> None:
    if not reps:
        raise ValueError("no repetitions to report")
    for rep in reps:
        if not _flows(rep):
            raise ValueError(f"repetition {rep.index} has no flows")
        for phase in rep.phases:
            if phase.seconds <= 0:
                raise ValueError(
                    f"repetition {rep.index} has a phase with non-positive duration "
                    f"({phase.seconds} s)"
                )


def _rep_gbps(pattern: Pattern, rep: Rep) -> float:
    if pattern is Pattern.PAIRS:
        flows = _flows(rep)
        return fmean(f.gbps for f in flows)
    if pattern in TIMED:
        return sum(f.gbps for f in _flows(rep))
    total = sum(f.delivered_bytes for f in _flows(rep))
    return total * 8 / sum(p.seconds for p in rep.phases) / 1e9


def _sweep_rows(pattern: Pattern, reps: Sequence[Rep]) -> list[dict]:
    by_size: dict[float, list[Rep]] = {}
    for rep in reps:
        if rep.size_mb is not None:
            by_size.setdefault(rep.size_mb, []).append(rep)
    rows = []
    for size, group in by_size.items():
        jcts = [sum(p.seconds for p in rep.phases) for rep in group]
        gbps = fmean(_rep_gbps(pattern, rep) for rep in group)
        rows.append(
            {
                "message_size_mb": size,
                "repetitions": len(group),
                "jct_mean": fmean(jcts),
                "jct_min": min(jcts),
                "jct_max": max(jcts),
                "jct_samples": jcts,
                "throughput_gbps": gbps,
                "effective_bandwidth_gbps": gbps,
                "total_data_transferred_bytes": sum(
                    f.delivered_bytes for rep in group for f in _flows(rep)
                ),
            }
        )
    return rows


def to_metrics(
    pattern: Pattern,
    reps: Sequence[Rep],
    *,
    measured_gbps: float | None,
    wall_seconds: float,
) -> WorkloadMetrics:
    """Shape repetitions into the public metrics; ``jct_seconds`` is wall time.

    Raises ``ValueError`` for no repetitions, a repetition without flows, or a
    phase that took no time: none has a throughput to report.
    """
    _validate(reps)
    flows = [f for rep in reps for f in _flows(rep)]
    headline = fmean(_rep_gbps(pattern, rep) for rep in reps)
    utilisation = None
    if pattern in _UTILISATION_PATTERNS and measured_gbps:
        utilisation = headline / measured_gbps * 100
    retransmits = [f.retransmits for f in flows if f.retransmits is not None]
    return WorkloadMetrics(
        jct_seconds=wall_seconds,
        throughput_gbps=headline,
        total_data_transferred_bytes=sum(f.delivered_bytes for f in flows),
        bandwidth_utilization_pct=utilisation,
        retransmits=sum(retransmits) if retransmits else None,
        fct_samples=[] if pattern in TIMED else [f.seconds for f in flows],
        sweep_results=[] if pattern in TIMED else _sweep_rows(pattern, reps),
    )


def _cell(value: object) -> str:
    return "" if value is None else str(value)


def write_flow_table(reps: Sequence[Rep], path: Path, *, idle: Sequence[str] = ()) -> None:
    """Write one CSV row per flow, then one ``idle`` row per host that carried none."""
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(_COLUMNS)
        for rep in reps:
            for f in _flows(rep):
                writer.writerow(
                    [
                        f.sender,
                        f.receiver,
                        rep.index,
                        _cell(rep.size_mb),
                        f.delivered_bytes,
                        f.seconds,
                        f.gbps,
                        _cell(f.retransmits),
                        _cell(f.lost_packets),
                        f.status,
                    ]
                )
        for host in idle:
            writer.writerow([host, "", "", "", "", "", "", "", "", "idle"])


def read_flow_table(path: Path) -> list[dict[str, str]]:
    """Read a CSV written by :func:`write_flow_table`."""
    with path.open(newline="") as handle:
        return list(csv.DictReader(handle))
