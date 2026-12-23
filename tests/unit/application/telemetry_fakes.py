"""Fake telemetry sources and managers for orchestrator, session and CLI tests."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from fabricgym._domain.fabric.deployed import DeployedNode, DeployedTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.telemetry_expectations import TelemetryRefused
from tests.conftest import make_deployed_topology


class FakeSource:
    """A node source whose freshness and recorded data the test decides.

    ``fresh`` / ``recorded`` of None mean every asked-for node; a set means
    only those. ``end_fresh`` is the strict end-of-run freshness reading
    (None: the same as ``fresh``), and ``end_fresh_error`` makes that reading
    fail. ``events`` is shared with the manager when one is given, so a test
    can read the order of starts, end-of-run readings and stops across sources.
    """

    def __init__(
        self,
        name: str,
        *,
        catalog: Sequence[str] = (),
        fresh: set[str] | None = None,
        recorded: set[str] | None = None,
        start_error: BaseException | None = None,
        recorded_error: BaseException | None = None,
        end_fresh: set[str] | None = None,
        end_fresh_error: BaseException | None = None,
        events: list[Any] | None = None,
    ) -> None:
        self.name = name
        self.metric_catalog = tuple(catalog)
        self.fresh = fresh
        self.recorded = recorded
        self.start_error = start_error
        self.recorded_error = recorded_error
        self.end_fresh = end_fresh
        self.end_fresh_error = end_fresh_error
        self.events: list[Any] = events if events is not None else []
        self.started_with: list[str] | None = None

    def start(self, nodes: Sequence[DeployedNode], topology: DeployedTopology) -> None:
        self.started_with = [n.name for n in nodes]
        self.events.append(("start", self.name))
        if self.start_error is not None:
            raise self.start_error

    def fresh_nodes(self, nodes: Sequence[str], *, strict: bool = False) -> set[str]:
        pool = self.fresh
        if strict:
            self.events.append(("end_fresh", self.name))
            if self.end_fresh_error is not None:
                raise self.end_fresh_error
            if self.end_fresh is not None:
                pool = self.end_fresh
        return set(nodes) if pool is None else pool & set(nodes)

    def recorded_nodes(self, nodes: Sequence[str], start_ms: int, end_ms: int) -> set[str]:
        if self.recorded_error is not None:
            raise self.recorded_error
        return set(nodes) if self.recorded is None else self.recorded & set(nodes)

    def stop(self) -> None:
        self.events.append(("stop", self.name))

    def diagnose(self, nodes: Sequence[str]) -> str:
        return f"{self.name} diagnosis: {', '.join(sorted(nodes))}"


class FakeManager:
    """A telemetry manager serving exactly the given sources."""

    def __init__(self, *sources: FakeSource) -> None:
        self.sources = {s.name: s for s in sources}
        self.events: list[Any] = []
        for s in sources:
            s.events = self.events
        self.asked: list[str] | None = None
        self.credential_store: Any = None

    def ensure_running(self, fresh_start: bool = False) -> bool:
        self.events.append("ensure_running")
        return False

    def node_sources(self, names: Iterable[str], credential_store: Any = None) -> list[FakeSource]:
        wanted = list(dict.fromkeys(names))
        self.asked = wanted
        self.credential_store = credential_store
        unserved = [n for n in wanted if n not in self.sources]
        if unserved:
            raise TelemetryRefused(f"cannot collect {', '.join(unserved)}")
        return [self.sources[n] for n in wanted]


def topology_with(declarations: dict[str, list[str] | None]) -> DeployedTopology:
    """Two hosts declaring nothing, plus a leaf per entry declaring those sources."""
    base = make_deployed_topology(num_hosts=2)
    hosts = [n.model_copy(update={"telemetry": []}) for n in base.nodes]
    template = base.nodes[0]
    switches = [
        template.model_copy(
            update={
                "name": name,
                "role": NodeRole.LEAF,
                "tier": 1,
                "kind": "sonic-vm",
                "fabric_ip": None,
                "control_address": f"172.20.1.{i + 1}",
                "telemetry": sources,
            }
        )
        for i, (name, sources) in enumerate(declarations.items())
    ]
    return base.model_copy(update={"nodes": [*hosts, *switches]})
