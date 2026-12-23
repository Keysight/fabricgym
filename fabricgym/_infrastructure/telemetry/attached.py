"""Attached-mode telemetry manager.

Attaches to a pre-provisioned gnmic + Prometheus stack
(telemetry/attached/README.md) instead of creating containers. Required
where container creation is impossible: inside docker-sonic-mgmt the
docker CLI addresses the HOST daemon, so `docker run -v` mount-source
paths resolve on the host filesystem, where FabricGym's just-written
config files don't exist. Restart/start/stop by NAME carry no paths and
are safe through that socket.
"""

import shutil
import subprocess
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

import structlog

from fabricgym._config.settings import CollectorSettings
from fabricgym._infrastructure.telemetry.docker_manager import TelemetryError
from fabricgym._infrastructure.telemetry.gnmi_source import GnmiReadings
from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter

if TYPE_CHECKING:
    from fabricgym._application.telemetry_sources import TelemetrySource
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.fabric.deployed import DeployedNode, DeployedTopology

logger = structlog.get_logger(__name__)


def _prometheus_reachable(prometheus_url: str) -> bool:
    from fabricgym._infrastructure.telemetry import prometheus as _prom

    try:
        _prom.PrometheusClient(url=prometheus_url).query_instant("vector(1)")
        return True
    except _prom.PrometheusError:
        return False


class AttachedGnmiSource(GnmiReadings):
    """The gnmi source on a pre-provisioned collector: refreshed, never created.

    ``stop`` leaves the collector alone; a gated collector is stopped by its
    session's teardown (``AttachedTelemetryManager.deactivate``).
    """

    def __init__(
        self,
        collector: CollectorSettings,
        prometheus_url: str,
        credential_store: "CredentialStore | None" = None,
    ) -> None:
        super().__init__(prometheus_url, collector.container_name)
        self.collector = collector
        self.credential_store = credential_store

    def start(self, nodes: "Sequence[DeployedNode]", topology: "DeployedTopology") -> None:
        assert self.collector.config_dir is not None
        GnmicAdapter().refresh(
            list(nodes),
            self.collector.config_dir,
            credential_store=self.credential_store,
            container_name=self.collector.container_name,
            exporter_url=self.collector.exporter_url,
        )

    def stop(self) -> None:
        pass


class AttachedTelemetryManager:
    """TelemetryManager implementation against a pre-provisioned stack.

    Lifecycle contract: `gated` (default) means the collector runs only
    while FabricGym is actively using it — starting its gnmi source
    (re)starts it via refresh, `deactivate()` stops it — so gNMI subscriptions against
    DUT telemetry servers never outlive a session and can't perturb (or
    be blamed for) other users' tests. `always-on` makes deactivate() a
    no-op. Prometheus is never touched in either variant.
    """

    def __init__(self, collector: CollectorSettings, prometheus_url: str) -> None:
        if collector.mode != "attached":
            raise ValueError(
                f"AttachedTelemetryManager requires collector.mode 'attached', got {collector.mode!r}"
            )
        assert collector.config_dir is not None  # enforced by CollectorSettings validator
        self.collector = collector
        self.prometheus_url = prometheus_url

    def ensure_running(self, fresh_start: bool = False) -> bool:
        """Verify the pre-provisioned Prometheus is reachable. Never starts
        anything (we don't own the stack); returns False ("not started by us").
        fresh_start is ignored with a warning — clearing a shared stack's
        history isn't ours to do."""
        if fresh_start:
            logger.warning(
                "attached_fresh_start_ignored",
                reason="stack is pre-provisioned and not owned by FabricGym",
            )
        if shutil.which("docker") is None:
            raise TelemetryError(
                "docker binary not found on PATH. Attached mode manages the "
                "pre-provisioned collector container via `docker` commands."
            )
        inspect = subprocess.run(
            ["docker", "inspect", self.collector.container_name],
            capture_output=True,
            text=True,
            check=False,
        )
        if inspect.returncode != 0:
            raise TelemetryError(
                f"pre-provisioned collector container '{self.collector.container_name}' "
                "not found. Attached mode expects the stack from "
                "telemetry/attached/README.md to be provisioned on this test server."
            )
        if not _prometheus_reachable(self.prometheus_url):
            raise TelemetryError(
                f"pre-provisioned Prometheus unreachable at {self.prometheus_url}. "
                "Attached mode expects the stack from telemetry/attached/README.md "
                "to be provisioned on this test server."
            )
        return False

    def node_sources(
        self,
        names: Iterable[str],
        credential_store: "CredentialStore | None" = None,
    ) -> "list[TelemetrySource]":
        """The node sources ``names`` asks for; attached mode serves ``gnmi`` only.

        Raises TelemetryRefused naming any other source: the pre-provisioned
        stack has no collector for it, and FabricGym cannot create one here.
        """
        from fabricgym._domain.telemetry_expectations import TelemetryRefused

        wanted = list(dict.fromkeys(names))
        unserved = [n for n in wanted if n != "gnmi"]
        if unserved:
            raise TelemetryRefused(
                f"Attached telemetry mode cannot collect {', '.join(unserved)}: the "
                "pre-provisioned stack runs a gNMI collector only (serves gnmi)."
            )
        if not wanted:
            return []
        return [AttachedGnmiSource(self.collector, self.prometheus_url, credential_store)]

    def deactivate(self) -> None:
        """Gated-lifecycle teardown: stop the collector by name (no paths →
        socket-safe). Called by session/fixture teardown, never by the
        orchestrator. No-op for always-on."""
        if self.collector.lifecycle != "gated":
            return
        subprocess.run(
            ["docker", "stop", self.collector.container_name],
            capture_output=True,
            text=True,
            check=False,
        )
        logger.info("attached_collector_stopped", container=self.collector.container_name)
