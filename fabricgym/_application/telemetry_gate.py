"""Driving a run's telemetry sources: start, the per-node freshness gate, the verdict.

One implementation serves the orchestrator, `TelemetrySession` and
`fabricgym telemetry verify`. A source is started for exactly the nodes that
expect it; before the workload every one of those nodes must be fresh, and
after it every expected (source, node) and (source, workload) must have
recorded data in the run window, and every node that recorded must still be
fresh as the window closes. Nothing here names a source: names come from
the declarations, behaviour from each source.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

import structlog

from fabricgym._application.exceptions import TelemetryError

if TYPE_CHECKING:
    from fabricgym._application.telemetry_sources import (
        TelemetrySource,
        WorkloadTelemetrySource,
    )
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.fabric.deployed import DeployedTopology
    from fabricgym._domain.telemetry_expectations import Expectations

logger = structlog.get_logger(__name__)

# How long every expected node has to show a fresh sample before the workload.
# 45 s clears one full 30 s sample window (the minimum some switches enforce on
# their OpenConfig path) plus slack; shorter reports "no data" on healthy nodes.
FRESHNESS_TIMEOUT_S = 45.0
POLL_INTERVAL_S = 2.0

# The manifest's `telemetry` block for a run with telemetry off (spec §4a).
DISABLED_BLOCK: dict[str, Any] = {"status": "disabled"}


class NodeSourceProvider(Protocol):
    """Hands out the node sources a set of source names asks for."""

    def node_sources(
        self, names: Iterable[str], credential_store: CredentialStore | None = None
    ) -> list[TelemetrySource]:
        """The sources ``names`` asks for; raises TelemetryRefused for any it cannot serve."""
        ...


@dataclass(frozen=True)
class StartedSource:
    """A node source this run started, and the nodes it covers."""

    source: TelemetrySource
    nodes: tuple[str, ...]


def start_sources(
    provider: NodeSourceProvider,
    expectations: Expectations,
    topology: DeployedTopology,
    credential_store: CredentialStore | None,
    started: list[StartedSource],
) -> None:
    """Start every node source the expectations name, each for exactly its nodes.

    Each source is appended to ``started`` *before* its ``start()``, so a
    caller that stops everything in ``started`` also stops a source whose
    start failed part way (its collector may already be up).

    Raises:
        TelemetryRefused: The provider cannot serve a named source.
        TelemetryError: A source failed to start. A ``TelemetryError`` from
            the source passes through unchanged, since it already names the
            problem; any other error is wrapped with the source's name.
    """
    if not expectations.by_source:
        return
    by_name = {node.name: node for node in topology.nodes}
    sources = provider.node_sources(sorted(expectations.by_source), credential_store)
    for source in sources:
        names = tuple(sorted(expectations.by_source[source.name]))
        started.append(StartedSource(source, names))
        try:
            source.start([by_name[n] for n in names], topology)
        except TelemetryError:
            raise
        except Exception as e:
            logger.error("telemetry_source_start_failed", source=source.name, error=str(e))
            raise TelemetryError(
                f"Telemetry source {source.name} failed to start for {', '.join(names)}: {e}\n\n"
                "The workload was not run: its result would be unmonitored."
            ) from e
        logger.info("telemetry_source_started", source=source.name, nodes=list(names))


def stale_nodes(
    started: Sequence[StartedSource], timeout_s: float | None = None
) -> dict[str, list[str]]:
    """Poll until every started source's nodes are fresh, or the timeout expires.

    Returns:
        Source name to the nodes still without a fresh sample, sorted; empty
        when every node is fresh. ``timeout_s`` of None means
        ``FRESHNESS_TIMEOUT_S``.
    """
    timeout = FRESHNESS_TIMEOUT_S if timeout_s is None else timeout_s
    pending = {s.source.name: set(s.nodes) for s in started}
    deadline = time.monotonic() + timeout
    while True:
        for s in started:
            waiting = pending[s.source.name]
            if waiting:
                waiting -= s.source.fresh_nodes(sorted(waiting))
        if not any(pending.values()) or time.monotonic() >= deadline:
            break
        time.sleep(POLL_INTERVAL_S)
    return {name: sorted(nodes) for name, nodes in sorted(pending.items()) if nodes}


def require_fresh(started: Sequence[StartedSource], timeout_s: float | None = None) -> None:
    """Raise TelemetryError naming each stale node, with its source's diagnosis."""
    stale = stale_nodes(started, timeout_s)
    if not stale:
        logger.info("telemetry_fresh", sources=[s.source.name for s in started])
        return
    timeout = FRESHNESS_TIMEOUT_S if timeout_s is None else timeout_s
    lines = "\n".join(f"  {name}: {', '.join(nodes)}" for name, nodes in stale.items())
    raise TelemetryError(
        f"No fresh telemetry within {timeout:.0f} s from:\n{lines}\n"
        "The workload was not run: its result would be unmonitored.\n\n"
        + diagnose_sources(started, stale)
    )


def stop_sources(started: Sequence[StartedSource]) -> None:
    """Stop every started source; a failed stop is logged, never raised.

    A stop loses no data, and raising here would replace the run's own outcome.
    """
    for s in started:
        try:
            s.source.stop()
        except Exception as e:
            logger.warning("telemetry_source_stop_failed", source=s.source.name, error=str(e))


@dataclass(frozen=True)
class EndOfRunReading:
    """One freshness reading per started node source, taken as the run window closes.

    A node can record samples early in the window and then go dark: a
    collector or reader that dies mid-run. Only a reading at the end of the
    window tells it apart from a node that collected throughout.
    """

    fresh: Mapping[str, frozenset[str]]
    """Node source name to its nodes with a sample within the source's freshness budget."""
    error: str | None = None
    """Why a source's reading could not be taken; its nodes' state is then unknown."""


def read_end_of_run(started: Sequence[StartedSource]) -> EndOfRunReading:
    """Read each started source's freshness once, as the run window closes.

    Never raises: a source whose backend cannot answer is recorded in
    ``error``, which fails the verdict as a read-back failure, so the caller
    still saves and exports before raising.
    """
    fresh: dict[str, frozenset[str]] = {}
    errors: list[str] = []
    for s in started:
        try:
            fresh[s.source.name] = frozenset(s.source.fresh_nodes(list(s.nodes), strict=True))
        except Exception as e:
            logger.error("telemetry_end_of_run_reading_failed", source=s.source.name, error=str(e))
            errors.append(
                f"Could not read whether telemetry source {s.source.name} was still "
                f"collecting at the end of the run: {e}"
            )
    return EndOfRunReading(fresh, "\n".join(errors) if errors else None)


@dataclass(frozen=True)
class TelemetryVerdict:
    """What each expectation recorded in the run window."""

    expectations: Expectations
    recorded: Mapping[str, list[str]]
    """Node source name to the expected nodes that recorded data, sorted."""
    workload_recorded: Mapping[str, bool]
    """Workload source name to whether the workload pushed data it counts."""
    stopped: Mapping[str, list[str]] = field(default_factory=dict)
    """Node source name to the nodes that recorded data but were not fresh at
    the end of the run: their collection stopped mid-run. Sorted; a miss."""
    error: str | None = None
    """Why some of what was recorded could not be read back, if it could not."""
    unread: tuple[str, ...] = ()
    """The node sources whose recording could not be read back: unknown, not missing."""

    @property
    def unrecorded_nodes(self) -> dict[str, list[str]]:
        """Node source name to the expected nodes that recorded nothing."""
        lost = {
            source: sorted(nodes - set(self.recorded.get(source, ())))
            for source, nodes in sorted(self.expectations.by_source.items())
            if source not in self.unread
        }
        return {source: nodes for source, nodes in lost.items() if nodes}

    @property
    def missing_nodes(self) -> dict[str, list[str]]:
        """Node source name to every node miss: recorded nothing, or stopped mid-run."""
        unrecorded = self.unrecorded_nodes
        merged = {
            source: sorted(set(unrecorded.get(source, ())) | set(self.stopped.get(source, ())))
            for source in sorted(set(unrecorded) | set(self.stopped))
        }
        return {source: nodes for source, nodes in merged.items() if nodes}

    @property
    def missing_workload(self) -> list[str]:
        """The workload sources the workload pushed nothing to."""
        return [
            source
            for source in sorted(self.expectations.workload)
            if not self.workload_recorded.get(source, False)
        ]

    @property
    def missing(self) -> list[tuple[str, str]]:
        """Each (source, node) or (source, "workload") that missed: recorded
        nothing, or (a node) stopped collecting mid-run."""
        pairs = [(s, node) for s, nodes in self.missing_nodes.items() for node in nodes]
        return pairs + [(s, "workload") for s in self.missing_workload]

    @property
    def passed(self) -> bool:
        return self.error is None and not self.missing

    def manifest_block(self) -> dict[str, Any]:
        block: dict[str, Any] = {
            "status": "ok" if self.passed else "failed",
            "expected": self.expectations.as_manifest(),
            "recorded": {source: list(nodes) for source, nodes in sorted(self.recorded.items())},
            "workload_recorded": dict(sorted(self.workload_recorded.items())),
        }
        stopped = {source: list(nodes) for source, nodes in sorted(self.stopped.items()) if nodes}
        if stopped:
            block["stopped_mid_run"] = stopped
        if self.error is not None:
            block["error"] = self.error
        return block

    def failure(self, started: Sequence[StartedSource]) -> TelemetryError:
        """The error a failed verdict raises: the read-back error, each miss, diagnoses."""
        parts = []
        if self.error is not None:
            parts.append(
                f"{self.error}\nA run whose telemetry cannot be read back is not a result."
            )
        unrecorded = [(s, node) for s, nodes in self.unrecorded_nodes.items() for node in nodes] + [
            (s, "workload") for s in self.missing_workload
        ]
        if unrecorded:
            parts.append(
                "Telemetry expected and not recorded during the run: "
                + ", ".join(f"({source}, {node})" for source, node in unrecorded)
                + "."
            )
        stopped = [(s, node) for s, nodes in sorted(self.stopped.items()) for node in nodes]
        if stopped:
            parts.append(
                "Telemetry collection stopped mid-run (data recorded, then no fresh "
                "sample at the end of the run): "
                + ", ".join(f"({source}, {node})" for source, node in stopped)
                + "."
            )
        message = (
            "\n".join(parts)
            + "\nmanifest.json:telemetry in the run directory records what each source "
            "recorded."
        )
        if self.missing_workload:
            message += f"\nThe workload pushed no data to {', '.join(self.missing_workload)}."
        diagnoses = diagnose_sources(started, self.missing_nodes)
        return TelemetryError(message + (f"\n\n{diagnoses}" if diagnoses else ""))


def judge(
    started: Sequence[StartedSource],
    workload_sources: Sequence[WorkloadTelemetrySource],
    expectations: Expectations,
    otel_manifest_block: Mapping[str, Any] | None,
    start_ms: int,
    end_ms: int,
    end_of_run: EndOfRunReading,
) -> TelemetryVerdict:
    """Ask every started source what it recorded in ``[start_ms, end_ms]``.

    A node that recorded data but was not fresh in ``end_of_run`` (taken by
    ``read_end_of_run`` as the window closed) stopped collecting mid-run, and
    is a miss. A node that went dark and recovered within its source's
    freshness budget is fresh again, and passes.

    Never raises for a backend failure: a source that cannot say what it
    recorded, or whose end-of-run reading failed, fails the verdict with an
    ``error`` (a run whose telemetry cannot be read back is not a result), and
    the caller still saves the run and exports before raising, so the
    workload's results and the recovery path survive. The other sources are
    still read, so the verdict keeps what is known.
    """
    recorded: dict[str, list[str]] = {}
    stopped: dict[str, list[str]] = {}
    errors: list[str] = [end_of_run.error] if end_of_run.error is not None else []
    unread: list[str] = []
    for s in started:
        try:
            found = s.source.recorded_nodes(list(s.nodes), start_ms, end_ms)
        except Exception as e:
            logger.error("telemetry_read_back_failed", source=s.source.name, error=str(e))
            errors.append(
                f"Could not read back what telemetry source {s.source.name} recorded: {e}"
            )
            unread.append(s.source.name)
            continue
        recorded[s.source.name] = sorted(found)
        fresh = end_of_run.fresh.get(s.source.name)
        if fresh is not None:  # None: the reading failed, already in errors
            gone = sorted(set(found) - fresh)
            if gone:
                stopped[s.source.name] = gone
    workload_recorded = {w.name: w.recorded(otel_manifest_block) for w in workload_sources}
    return TelemetryVerdict(
        expectations,
        recorded,
        workload_recorded,
        stopped=stopped,
        error="\n".join(errors) if errors else None,
        unread=tuple(unread),
    )


def diagnose_sources(
    started: Sequence[StartedSource], nodes_by_source: Mapping[str, list[str]]
) -> str:
    """Each started source's diagnosis for its nodes in ``nodes_by_source``."""
    texts = []
    for s in started:
        nodes = nodes_by_source.get(s.source.name)
        if not nodes:
            continue
        try:
            texts.append(s.source.diagnose(nodes))
        except Exception as e:  # a diagnosis must never hide the failure it explains
            texts.append(f"{s.source.name}: no diagnosis ({e})")
    return "\n\n".join(texts)
