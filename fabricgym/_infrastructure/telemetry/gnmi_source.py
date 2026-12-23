"""The gnmi telemetry source: a gNMI collector for the nodes that expect it.

The collector (gnmic, or the polling exporter) serves its series on the
collector slot, and Prometheus scrapes them. Its series carry the target's
node name in the ``source`` label.
"""

from __future__ import annotations

import time
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from fabricgym._infrastructure.telemetry import freshness, verification
from fabricgym._infrastructure.telemetry.exporter import GNMIC_METRICS
from fabricgym._infrastructure.telemetry.prometheus import PrometheusClient, PrometheusError

if TYPE_CHECKING:
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.fabric.deployed import DeployedNode, DeployedTopology
    from fabricgym._infrastructure.telemetry.managed_collector import ManagedCollector

logger = structlog.get_logger(__name__)

NODE_LABEL = "source"
# A node's newest data sample may be this old and still count as flowing.
FRESHNESS_BUDGET_S = 60.0
# How long to wait for Prometheus to apply a reloaded scrape config.
_SCRAPE_APPLY_TIMEOUT_S = 10.0


def reload_prometheus(prometheus_url: str) -> None:
    """Ask Prometheus to reload its configuration (POST /-/reload).

    The telemetry stack's docker-compose.yml starts Prometheus with
    --web.enable-lifecycle. A failed reload is only logged: the scrape
    interval check that follows names the consequence.
    """
    try:
        req = urllib.request.Request(f"{prometheus_url}/-/reload", method="POST")
        with urllib.request.urlopen(req, timeout=5):
            pass
        logger.info("prometheus_config_reloaded")
    except Exception as e:
        logger.warning("prometheus_reload_failed", error=str(e))


def verify_scrape_interval(
    prometheus_url: str, interval_s: int, scrape_path: Path, *, job: str | None = None
) -> None:
    """Raise ScrapeConfigNotLoaded unless Prometheus scrapes ``job`` every ``interval_s``.

    ``job`` is the scrape job FabricGym wrote to ``scrape_path``; gnmic's by default.

    Reads the loaded configuration back through the targets API, so a
    Prometheus that mounts another workspace's config, or an older
    docker-compose.yml without the scrape directory, is caught here rather
    than discovered later as coarse telemetry.
    """
    from fabricgym._infrastructure.telemetry import GNMIC_SCRAPE_JOB, ScrapeConfigNotLoaded
    from fabricgym._infrastructure.telemetry import prometheus as _prom

    job = job or GNMIC_SCRAPE_JOB
    client = _prom.PrometheusClient(prometheus_url, timeout=5)
    expected = f"{interval_s}s"
    deadline = time.monotonic() + _SCRAPE_APPLY_TIMEOUT_S
    reported: str | None = None
    while True:
        try:
            reported = client.scrape_intervals().get(job)
        except PrometheusError as e:
            reported = f"unreadable ({e})"
        if reported == expected:
            logger.info("scrape_interval_verified", job=job, interval=expected)
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    found = f"no {job} job" if reported is None else f"an interval of {reported}"
    raise ScrapeConfigNotLoaded(
        f"Prometheus at {prometheus_url} reports {found} for {job}, not {expected}. "
        f"FabricGym wrote that job to {scrape_path}, and the running Prometheus does not "
        "read it: it belongs to another installation or workspace, or this stack was "
        "started before an upgrade added the scrape directory. If "
        "`fabricgym telemetry status` lists this workspace's services, restart them with "
        "`fabricgym telemetry stop` and then `fabricgym telemetry start`; stop reaches "
        "only this installation's stack. Otherwise the Prometheus on that port is "
        "someone else's: FabricGym leaves it alone, and its owner has to stop it."
    )


class GnmiReadings:
    """What every gnmi source reads back from Prometheus, however it collects."""

    name = "gnmi"
    metric_catalog: Sequence[str] = GNMIC_METRICS

    def __init__(self, prometheus_url: str, container_name: str) -> None:
        self.prometheus_url = prometheus_url
        self.container_name = container_name

    def _client(self) -> PrometheusClient:
        return PrometheusClient(url=self.prometheus_url)

    def fresh_nodes(self, nodes: Sequence[str], *, strict: bool = False) -> set[str]:
        found = freshness.fresh_nodes(
            self._client(),
            verification.DATA_SERIES_REGEX,
            NODE_LABEL,
            FRESHNESS_BUDGET_S,
            strict=strict,
        )
        return found & set(nodes)

    def recorded_nodes(self, nodes: Sequence[str], start_ms: int, end_ms: int) -> set[str]:
        found = freshness.recorded_nodes(
            self._client(), verification.DATA_SERIES_REGEX, NODE_LABEL, start_ms, end_ms
        )
        return found & set(nodes)

    def diagnose(self, nodes: Sequence[str]) -> str:
        """The series check (none at all, raw names, or stale) and the collector's log tail."""
        series = verification.diagnose_telemetry(self.prometheus_url)
        logs = verification.recent_gnmic_logs(container_name=self.container_name, lines=30)
        return (
            f"gnmi nodes without data: {', '.join(sorted(nodes))}\n"
            f"Diagnostic:\n{series}\n\n"
            f"Recent {self.container_name} logs:\n{logs}"
        )


class GnmiSource(GnmiReadings):
    """This installation's managed gNMI collector, started for one run."""

    def __init__(
        self,
        project_dir: Path,
        prometheus_url: str,
        scrape_interval_s: int,
        collector: ManagedCollector,
        credential_store: CredentialStore | None = None,
    ) -> None:
        super().__init__(prometheus_url, collector.name)
        self.project_dir = project_dir
        self.scrape_interval_s = scrape_interval_s
        self.collector = collector
        self.credential_store = credential_store

    def start(self, nodes: Sequence[DeployedNode], topology: DeployedTopology) -> None:
        """Write the collector config for ``nodes``, start it, and point Prometheus at it."""
        from fabricgym._infrastructure.telemetry import (
            POLLING_SCRAPE_INTERVAL_S,
            write_gnmic_scrape_config,
        )
        from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter

        devices = list(nodes)
        adapter = GnmicAdapter()
        config_path = (self.project_dir / "gnmic.yaml").resolve()
        adapter.generate_config(
            devices, config_path, sidecar_credentials=None, credential_store=self.credential_store
        )
        adapter.start(
            config_path, devices, credential_store=self.credential_store, collector=self.collector
        )
        logger.info("gnmic_started", devices=[d.name for d in devices])

        interval_s = (
            POLLING_SCRAPE_INTERVAL_S if adapter.needs_polling(devices) else self.scrape_interval_s
        )
        scrape_path = write_gnmic_scrape_config(self.project_dir, interval_s=interval_s)
        reload_prometheus(self.prometheus_url)
        verify_scrape_interval(self.prometheus_url, interval_s, scrape_path)

    def stop(self) -> None:
        self.collector.stop()
