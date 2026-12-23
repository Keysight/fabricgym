"""Context-managed telemetry lifecycle for harness embedders.

Owns the ensure-running / start sources / per-node freshness / teardown
ordering invariant that embedding conftests previously hand-coded.
"""

from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fabricgym._application import telemetry_gate
from fabricgym._application.exceptions import TelemetryError

if TYPE_CHECKING:
    from fabricgym._application.orchestrator import TelemetryManager
    from fabricgym._application.telemetry_sources import TelemetrySource
    from fabricgym._config.settings import CollectorSettings
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.fabric.deployed import DeployedNode, DeployedTopology


class TelemetryUnavailableError(TelemetryError):
    """The telemetry stack is not present/reachable — callers may skip, not fail.

    Since: v1.0.0
    """


class TelemetrySession:
    """Manages the telemetry stack's lifecycle for a run: open/close, refresh, health checks.

    The entry point for a harness that embeds FabricGym (a pytest conftest,
    for example) and runs its own tests while switch telemetry is collected.
    It owns the ordering the orchestrator otherwise owns: check the stack,
    start each telemetry source the topology's nodes declare, prove every
    node's data is fresh, and tear down on every exit path once a collector
    may have been touched. With ``collector`` it drives a pre-provisioned (attached)
    stack; without it, the stack FabricGym's settings select. It also
    satisfies the orchestrator's telemetry-manager protocol by delegation,
    so one session can be handed to an orchestrator as well.

    The name stutters as `telemetry.TelemetrySession`; that is accepted, and
    kept rather than renamed to a vaguer word.

    A missing or unreachable stack raises
    [`TelemetryUnavailableError`][fabricgym.telemetry.TelemetryUnavailableError],
    which a caller may turn into a skip; any later failure raises a plain
    ``TelemetryError`` and should fail the run.

    Example:
        ```python {.illustrative}
        from fabricgym.telemetry import TelemetrySession, TelemetryUnavailableError

        try:
            with TelemetrySession(topology, credential_store) as telemetry:
                run_my_test()
                telemetry.refresh()  # after a switch reboot reassigns counter ids
                run_my_test()
        except TelemetryUnavailableError as exc:
            pytest.skip(f"no telemetry stack: {exc}")
        ```

    Args:
        topology: The deployed fabric whose nodes' declared telemetry is collected.
        credential_store: Holds the mTLS credentials that nodes' ``gnmi``
            blocks reference; None suffices when no node needs mTLS.
        collector: Attached-collector settings. When given, the session uses
            the pre-provisioned stack they describe and never starts one.
        prometheus_url: Prometheus to check for fresh data in attached mode;
            None means ``http://localhost:9090``. Ignored otherwise.
        project_dir: Directory holding the managed stack's
            ``docker-compose.yml``; None means ``./telemetry``. Used only
            when neither ``collector`` nor ``manager`` is given and the
            settings select managed mode.
        manager: A ready telemetry manager to delegate to instead of building
            one; used by tests.

    Since: v1.0.0
    """

    def __init__(
        self,
        topology: "DeployedTopology",
        credential_store: "CredentialStore | None" = None,
        *,
        collector: "CollectorSettings | None" = None,
        prometheus_url: str | None = None,
        project_dir: Path | None = None,
        manager: Any | None = None,
    ) -> None:
        self._topology = topology
        self._credential_store = credential_store
        self._started: list[telemetry_gate.StartedSource] = []
        self._manager: "TelemetryManager"
        if manager is not None:
            self._manager = manager
        elif collector is not None:
            from fabricgym._infrastructure.telemetry.attached import (
                AttachedTelemetryManager,
            )

            self._manager = AttachedTelemetryManager(
                collector=collector,
                prometheus_url=prometheus_url or "http://localhost:9090",
            )
        else:
            from fabricgym._infrastructure.telemetry.factory import (
                create_telemetry_manager,
            )

            self._manager = create_telemetry_manager(project_dir=project_dir)

    def open(self) -> "TelemetrySession":
        """Check the stack, start every node's sources, and prove each node is fresh.

        Starts each telemetry source the topology's nodes declare, for exactly
        the nodes that declare it, then waits until every node shows a fresh
        sample for each of its sources. Any failure after the stack check
        calls ``close()`` before re-raising.

        Returns:
            The session itself, for use as a context manager.

        Raises:
            TelemetryUnavailableError: The stack is not present or not reachable.
            TelemetryRefused: The topology was built before nodes declared
                their telemetry (rebuild it), no node declares a source, or a
                node declares one this stack cannot collect.
            TelemetryError: A source failed to start, or a node had no fresh
                data in time; the message names each stale node and carries
                its source's diagnosis.
        """
        try:
            self._manager.ensure_running()
        except TelemetryError as exc:
            raise TelemetryUnavailableError(str(exc)) from exc
        # From here on the stack exists: every exit path must tear down,
        # because a source may already have (re)started its collector.
        try:
            from fabricgym._domain.telemetry_expectations import expectations_for

            expectations = expectations_for(self._topology.nodes, [])
            telemetry_gate.start_sources(
                self._manager, expectations, self._topology, self._credential_store, self._started
            )
            telemetry_gate.require_fresh(self._started)
        except BaseException:
            self.close()
            raise
        return self

    def close(self) -> None:
        """Stop the sources this session started.

        A managed collector (this installation's own container) is always
        removed, so its gNMI subscriptions end with the session. An attached
        collector is stopped when its lifecycle is ``gated`` and left running
        when it is ``always-on``. The stack itself keeps running either way.
        """
        started, self._started = self._started, []
        telemetry_gate.stop_sources(started)
        deactivate = getattr(self._manager, "deactivate", None)
        if deactivate is not None:
            deactivate()

    def __enter__(self) -> "TelemetrySession":
        return self.open()

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def refresh(self) -> None:
        """Restart every source ``open()`` started, and prove each node is fresh again.

        For use after a switch reboot reassigns counter ids, or after
        certificates rotate.

        Raises:
            TelemetryError: A source failed to restart, or a node had no fresh
                data in time.
        """
        by_name = {node.name: node for node in self._topology.nodes}
        for s in self._started:
            s.source.start([by_name[n] for n in s.nodes], self._topology)
        telemetry_gate.require_fresh(self._started)

    # --- orchestrator TelemetryManager protocol, by delegation -------------
    def ensure_running(self, fresh_start: bool = False) -> bool:
        """Make sure the stack is up; True when this call started it.

        An attached stack is only checked, never started, and ignores
        ``fresh_start`` with a warning.

        Args:
            fresh_start: Restart a managed stack with its history cleared.
        """
        return self._manager.ensure_running(fresh_start=fresh_start)

    def node_sources(
        self, names: Iterable[str], credential_store: "CredentialStore | None" = None
    ) -> "list[TelemetrySource]":
        """The node sources ``names`` asks for, as the orchestrator's protocol requires.

        The session owns its collectors' lifetime: stopping one of these
        sources leaves its collector running, and ``close()`` stops it.

        Args:
            names: The telemetry source names, as nodes declare them.
            credential_store: Holds the mTLS credentials that nodes' ``gnmi``
                blocks reference.

        Raises:
            TelemetryRefused: A name is a source this stack cannot collect.
        """
        return [
            _SessionOwnedSource(source)
            for source in self._manager.node_sources(names, credential_store)
        ]


class _SessionOwnedSource:
    """A source whose ``stop()`` is left to the session that owns its collector."""

    def __init__(self, source: "TelemetrySource") -> None:
        self._source = source
        self.name = source.name
        self.metric_catalog = source.metric_catalog

    def start(self, nodes: "Sequence[DeployedNode]", topology: "DeployedTopology") -> None:
        self._source.start(nodes, topology)

    def fresh_nodes(self, nodes: Sequence[str], *, strict: bool = False) -> set[str]:
        return self._source.fresh_nodes(nodes, strict=strict)

    def recorded_nodes(self, nodes: Sequence[str], start_ms: int, end_ms: int) -> set[str]:
        return self._source.recorded_nodes(nodes, start_ms, end_ms)

    def stop(self) -> None:
        pass

    def diagnose(self, nodes: Sequence[str]) -> str:
        return self._source.diagnose(nodes)
