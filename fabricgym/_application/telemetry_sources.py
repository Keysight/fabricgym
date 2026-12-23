"""The runtime protocols every telemetry source implements.

A node source collects from a set of nodes and answers, per node, whether
data is fresh and whether any landed in the run window. A workload source
answers whether the run's workload pushed any data. The source names and
where each can run are metadata in `fabricgym._domain.telemetry_sources`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from fabricgym._domain.fabric.deployed import DeployedNode, DeployedTopology


class TelemetrySource(Protocol):
    """Collects telemetry from nodes for one run."""

    name: str
    metric_catalog: Sequence[str]
    """The Prometheus metrics the export queries for this source."""

    def start(self, nodes: Sequence[DeployedNode], topology: DeployedTopology) -> None:
        """Start collecting from exactly ``nodes``; raise if collection cannot start."""
        ...

    def fresh_nodes(self, nodes: Sequence[str], *, strict: bool = False) -> set[str]:
        """Of ``nodes``, those with a data sample newer than the freshness budget.

        A backend that cannot answer means no fresh nodes, unless ``strict``:
        then it raises, as ``recorded_nodes`` does.
        """
        ...

    def recorded_nodes(self, nodes: Sequence[str], start_ms: int, end_ms: int) -> set[str]:
        """Of ``nodes``, those with data in ``[start_ms, end_ms]``."""
        ...

    def stop(self) -> None:
        """Stop collecting; called whatever the run's outcome."""
        ...

    def diagnose(self, nodes: Sequence[str]) -> str:
        """Text explaining why ``nodes`` lack data, for a failure message."""
        ...


class WorkloadTelemetrySource(Protocol):
    """Telemetry the run's workload pushes itself."""

    name: str

    def recorded(self, otel_manifest_block: Mapping[str, Any] | None) -> bool:
        """Whether the workload pushed any data this source counts."""
        ...
