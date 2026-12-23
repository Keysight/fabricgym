"""What a run must record: the sources its nodes and its workload declare."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from fabricgym._domain.fabric.bound import BoundNode
from fabricgym._domain.fabric.deployed import DeployedNode


class TelemetryRefused(Exception):
    """The run's telemetry declarations cannot produce a recording."""


@dataclass(frozen=True)
class Expectations:
    """The telemetry a run must produce, by source."""

    by_source: Mapping[str, frozenset[str]]
    """Node-scope source name to the nodes that must produce it."""
    workload: frozenset[str]
    """Workload-scope sources the run's workload pushes."""

    def is_empty(self) -> bool:
        return not self.by_source and not self.workload

    def as_manifest(self) -> dict[str, Any]:
        return {
            "nodes": {source: sorted(nodes) for source, nodes in sorted(self.by_source.items())},
            "workload": sorted(self.workload),
        }


def expectations_for(
    nodes: Sequence[DeployedNode | BoundNode], workload_telemetry: Sequence[str]
) -> Expectations:
    """Group the nodes' declared sources, add the workload's, and refuse an empty result.

    Raises TelemetryRefused when a node's topology was built before telemetry
    declarations existed, or when nothing at all is expected.
    """
    undeclared = [n for n in nodes if n.telemetry is None]
    if undeclared:
        # A deployed file keeps what its build recorded: a rebuild alone
        # leaves it as it was, so it needs a redeploy too.
        remedy = (
            "rebuild and redeploy it (`fabric build`, then `fabric deploy`)"
            if any(isinstance(n, DeployedNode) for n in undeclared)
            else "rebuild it (`fabric build`)"
        )
        raise TelemetryRefused(
            f"The topology was built before nodes declared their telemetry (nodes: "
            f"{', '.join(sorted(n.name for n in undeclared))}); {remedy}."
        )
    grouped: dict[str, set[str]] = {}
    for n in nodes:
        for source in n.telemetry or []:
            grouped.setdefault(source, set()).add(n.name)
    expectations = Expectations(
        by_source={source: frozenset(names) for source, names in grouped.items()},
        workload=frozenset(workload_telemetry),
    )
    if expectations.is_empty():
        raise TelemetryRefused(
            "Nothing would be recorded: every node's kind declares `telemetry: none` "
            "and the workload declares no telemetry."
        )
    return expectations
