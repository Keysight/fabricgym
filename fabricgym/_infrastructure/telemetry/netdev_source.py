"""The netdev telemetry source: kernel interface counters of containerlab nodes.

A reader container (``telemetry/netdev-exporter/``) runs with ``--pid host``,
finds each node's processes by container ID in ``/proc/*/cgroup``, and
serves the fabric ports' ``/proc/<pid>/net/dev`` counters on port 9117. It
joins the telemetry stack's Compose network, not the host network: on
Docker Desktop Prometheus cannot reach a host-network container, while a
container on its own network it reaches by name. Its series carry the node
in the ``node`` label and the NOS port in ``interface``.

The container is this installation's: ``fabricgym-netdev-<id8>``, with the
installation labels. It is removed only when its ``fabricgym.bootstrap``
label is this installation's, the ownership rule gnmic's collector follows.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from fabricgym._application.exceptions import TelemetryError
from fabricgym._config.installation.identity import (
    InstallationIdentity,
    LabelOwner,
    current_identity,
)
from fabricgym._infrastructure.telemetry import freshness
from fabricgym._infrastructure.telemetry.gnmi_source import (
    FRESHNESS_BUDGET_S,
    reload_prometheus,
    verify_scrape_interval,
)
from fabricgym._infrastructure.telemetry.prometheus import PrometheusClient, PrometheusError

if TYPE_CHECKING:
    from fabricgym._domain.fabric.deployed import DeployedNode, DeployedTopology

logger = structlog.get_logger(__name__)

COMPONENT = "netdev-reader"
IMAGE_REPO = "fabricgym-netdev-exporter"
EXPORTER_PORT = 9117
SCRAPE_JOB = "netdev"
NODE_LABEL = "node"
NETDEV_METRICS: tuple[str, ...] = (
    "fabricgym_iface_in_octets",
    "fabricgym_iface_out_octets",
    "fabricgym_iface_in_errors",
    "fabricgym_iface_out_errors",
    "fabricgym_iface_in_discards",
    "fabricgym_iface_out_discards",
    "fabricgym_iface_in_multicast_pkts",
)
# The data families only: the reader's fabricgym_netdev_target_up gauge keeps
# reporting while a node's counters are gone, so it never counts as data.
DATA_SERIES_REGEX = "|".join(NETDEV_METRICS)
UP_METRIC = "fabricgym_netdev_target_up"


def _docker(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=False)


def netdev_container_name(identity: InstallationIdentity) -> str:
    """This installation's reader container: ``fabricgym-netdev-<id8>``."""
    return f"fabricgym-netdev-{identity.id8}"


def netdev_image_tag(exporter_dir: Path) -> str:
    """``fabricgym-netdev-exporter:<12 hex>``, a hash of the reader's files.

    Every file's path and contents count, bytecode caches excepted, so an
    edit to the reader builds a new image instead of serving a stale one.
    """
    digest = hashlib.sha256()
    files = sorted(
        (p.relative_to(exporter_dir).as_posix(), p)
        for p in exporter_dir.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
    )
    for rel, path in files:
        digest.update(rel.encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return f"{IMAGE_REPO}:{digest.hexdigest()[:12]}"


def netdev_targets(
    nodes: Sequence[DeployedNode], topology: DeployedTopology
) -> list[dict[str, Any]]:
    """The reader's targets: per node, its container and fabric ports.

    ``ports`` maps the container-side interface to the NOS port name. The
    containerlab deployer records, per node, the ports whose link endpoint
    differs from the NOS name (a kind mapping's ``endpoint_format``:
    docker-sonic-vs's Ethernet0 is eth1); every other port is its NOS name.
    ``container_id`` is the node's recorded container reference, its name;
    ``start`` resolves it to the full ID the reader matches.
    """
    stash = topology.platform_stash.get("containerlab") or {}
    endpoints: dict[str, dict[str, str]] = stash.get("endpoints") or {}
    targets = []
    for node in nodes:
        renamed = endpoints.get(node.name, {})
        container = (node.executor.model_extra or {}).get("container_id")
        if not container:
            raise TelemetryError(
                f"netdev cannot read node {node.name}: its deployed record names no "
                "container. Redeploy the fabric."
            )
        targets.append(
            {
                "node": node.name,
                "container_id": str(container),
                "ports": {renamed.get(i.name, i.name): i.name for i in node.interfaces},
            }
        )
    return targets


def _resolve_container_ids(targets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``targets`` with each container reference replaced by its full ID."""
    refs = [t["container_id"] for t in targets]
    result = _docker(["container", "inspect", *refs])
    try:
        body = json.loads(result.stdout or "[]")
    except json.JSONDecodeError:
        body = []
    ids: dict[str, str] = {}
    for item in body:
        full = str(item.get("Id", ""))
        ids[str(item.get("Name", "")).lstrip("/")] = full
        ids[full] = full
    missing = [t["node"] for t in targets if t["container_id"] not in ids]
    if missing:
        detail = result.stderr.strip() or "no such container"
        raise TelemetryError(
            f"netdev cannot read {', '.join(missing)}: Docker has no container for "
            f"{'it' if len(missing) == 1 else 'them'} ({detail}). Is the fabric deployed?"
        )
    return [{**t, "container_id": ids[t["container_id"]]} for t in targets]


def docker_run_args(
    *, name: str, image: str, network: str, label_args: list[str], config_json: str
) -> list[str]:
    """``docker`` arguments that start the reader.

    ``--pid host`` lets it see the nodes' processes; it needs nothing else.
    The root filesystem is read-only, no capability is kept, nothing is
    mounted (no Docker socket), and it is never privileged or on the host
    network. The targets travel in ``NETDEV_CONFIG``, so no file has to be
    visible to the Docker daemon.
    """
    return [
        "run",
        "-d",
        "--name",
        name,
        *label_args,
        "--network",
        network,
        "--pid",
        "host",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "-e",
        f"NETDEV_CONFIG={config_json}",
        image,
    ]


def write_netdev_scrape_config(project_dir: Path, *, container_name: str, interval_s: int) -> Path:
    """Write the netdev scrape job into ``<project_dir>/prometheus/scrape.d/``.

    Prometheus reaches the reader by container name on the Compose network.
    The timeout equals the interval, as gnmic's job does.
    """
    from fabricgym._infrastructure.telemetry import SCRAPE_CONFIG_DIR

    directory = project_dir / SCRAPE_CONFIG_DIR
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{SCRAPE_JOB}.yml"
    path.write_text(
        "# Generated by FabricGym for each run; edits are overwritten.\n"
        "scrape_configs:\n"
        f"  - job_name: '{SCRAPE_JOB}'\n"
        f"    scrape_interval: {interval_s}s\n"
        f"    scrape_timeout: {interval_s}s\n"
        "    static_configs:\n"
        f"      - targets: ['{container_name}:{EXPORTER_PORT}']\n"
    )
    return path


def _my_reader_id(identity: InstallationIdentity) -> str | None:
    """The ID of this installation's reader container, None when there is none.

    A container with the name but another installation's label is not mine.
    """
    name = netdev_container_name(identity)
    result = _docker(["container", "inspect", name])
    if result.returncode != 0 and "no such" not in result.stderr.lower():
        raise TelemetryError(
            f"Could not inspect the netdev reader '{name}': "
            f"{result.stderr.strip() or 'docker container inspect failed'}"
        )
    try:
        body = json.loads(result.stdout or "[]")
    except json.JSONDecodeError as e:
        raise TelemetryError(f"`docker container inspect` printed no JSON: {e}") from e
    for item in body:
        labels = (item.get("Config") or {}).get("Labels") or {}
        if identity.label_owner(labels) is LabelOwner.MINE:
            return str(item.get("Id") or name)
    return None


def netdev_readers(identity: InstallationIdentity | None = None) -> list[str]:
    """This installation's reader container, by name; empty when none exists."""
    identity = identity or current_identity()
    return [netdev_container_name(identity)] if _my_reader_id(identity) else []


def stop_netdev(project_dir: Path, identity: InstallationIdentity | None = None) -> list[str]:
    """Remove this installation's reader and its scrape job; another's stays.

    Returns:
        The container names removed, empty when none was running.
    """
    from fabricgym._infrastructure.telemetry import SCRAPE_CONFIG_DIR

    identity = identity or current_identity()
    (project_dir / SCRAPE_CONFIG_DIR / f"{SCRAPE_JOB}.yml").unlink(missing_ok=True)
    container = _my_reader_id(identity)
    if container is None:
        return []
    name = netdev_container_name(identity)
    result = _docker(["rm", "-f", container])
    if result.returncode != 0:
        raise TelemetryError(
            f"Could not remove the netdev reader '{name}': {result.stderr.strip()}"
        )
    logger.info("netdev_reader_stopped", container=name)
    return [name]


class NetdevSource:
    """This installation's netdev reader, started for one run's containerlab nodes.

    Args:
        project_dir: The telemetry stack's project directory (its
            docker-compose.yml, and the scrape directory Prometheus reads).
        prometheus_url: The stack's Prometheus.
        scrape_interval_s: How often Prometheus scrapes the reader.
        identity: The installation; None means the one this process runs in.
        run_marker: The run's in-progress marker, stamped as ``fabricgym.run``.
        exporter_dir: The reader's build directory; None means the workspace's
            ``telemetry/netdev-exporter``.
    """

    name = "netdev"
    metric_catalog: Sequence[str] = NETDEV_METRICS

    def __init__(
        self,
        project_dir: Path,
        prometheus_url: str,
        scrape_interval_s: int,
        *,
        identity: InstallationIdentity | None = None,
        run_marker: Path | None = None,
        exporter_dir: Path | None = None,
    ) -> None:
        self.project_dir = project_dir
        self.prometheus_url = prometheus_url
        self.scrape_interval_s = scrape_interval_s
        self._identity = identity
        self.run_marker = run_marker
        self._exporter_dir = exporter_dir

    @property
    def identity(self) -> InstallationIdentity:
        if self._identity is None:
            self._identity = current_identity()
        return self._identity

    @property
    def container_name(self) -> str:
        return netdev_container_name(self.identity)

    def exporter_dir(self) -> Path:
        if self._exporter_dir is not None:
            return self._exporter_dir
        from fabricgym._config.installation.api import current

        return current().workspace / "telemetry" / "netdev-exporter"

    def network(self) -> str:
        """The stack's Compose network; raises TelemetryError when it does not exist."""
        from fabricgym._infrastructure.telemetry.docker_manager import DockerComposeManager

        try:
            project = DockerComposeManager(self.project_dir, self.identity).project_name
        except ValueError as e:
            raise TelemetryError(f"netdev needs the telemetry stack: {e}") from e
        network = f"{project}_default"
        result = _docker(["network", "inspect", network])
        if result.returncode != 0:
            raise TelemetryError(
                f"The telemetry stack's network {network} does not exist, so the netdev "
                "reader has nowhere for Prometheus to reach it. Start the stack with "
                "`fabricgym telemetry start`."
            )
        return network

    def _ensure_image(self) -> str:
        build_dir = self.exporter_dir()
        if not (build_dir / "Dockerfile").is_file():
            raise TelemetryError(
                f"The netdev reader's build directory {build_dir} has no Dockerfile; "
                "run `fabricgym setup` to restore the workspace's telemetry files."
            )
        tag = netdev_image_tag(build_dir)
        if _docker(["image", "inspect", tag]).returncode == 0:
            return tag
        logger.info("netdev_image_building", tag=tag)
        result = _docker(["build", "-t", tag, str(build_dir)])
        if result.returncode != 0:
            raise TelemetryError(
                f"Could not build the netdev reader image {tag}: {result.stderr.strip()[-2000:]}"
            )
        return tag

    def start(self, nodes: Sequence[DeployedNode], topology: DeployedTopology) -> None:
        """Start the reader for ``nodes`` and point Prometheus at it."""
        targets = _resolve_container_ids(netdev_targets(nodes, topology))
        network = self.network()
        image = self._ensure_image()
        stop_netdev(self.project_dir, self.identity)  # an earlier run's, left behind
        run = None if self.run_marker is None else str(self.run_marker)
        args = docker_run_args(
            name=self.container_name,
            image=image,
            network=network,
            label_args=self.identity.docker_label_args(component=COMPONENT, run=run),
            config_json=json.dumps({"targets": targets}),
        )
        result = _docker(args)
        if result.returncode != 0:
            raise TelemetryError(
                f"Could not start the netdev reader '{self.container_name}': "
                f"{result.stderr.strip()}"
            )
        logger.info("netdev_reader_started", nodes=[t["node"] for t in targets])
        scrape_path = write_netdev_scrape_config(
            self.project_dir, container_name=self.container_name, interval_s=self.scrape_interval_s
        )
        reload_prometheus(self.prometheus_url)
        verify_scrape_interval(
            self.prometheus_url, self.scrape_interval_s, scrape_path, job=SCRAPE_JOB
        )

    def _client(self) -> PrometheusClient:
        return PrometheusClient(url=self.prometheus_url)

    def fresh_nodes(self, nodes: Sequence[str], *, strict: bool = False) -> set[str]:
        found = freshness.fresh_nodes(
            self._client(), DATA_SERIES_REGEX, NODE_LABEL, FRESHNESS_BUDGET_S, strict=strict
        )
        return found & set(nodes)

    def recorded_nodes(self, nodes: Sequence[str], start_ms: int, end_ms: int) -> set[str]:
        found = freshness.recorded_nodes(
            self._client(), DATA_SERIES_REGEX, NODE_LABEL, start_ms, end_ms
        )
        return found & set(nodes)

    def stop(self) -> None:
        stop_netdev(self.project_dir, self.identity)
        reload_prometheus(self.prometheus_url)

    def diagnose(self, nodes: Sequence[str]) -> str:
        """Each node's reader target state, the reader's state, and its log tail."""
        lines = [f"netdev nodes without data: {', '.join(sorted(nodes))}"]
        try:
            up = {
                r.metric.get(NODE_LABEL, ""): r.numeric_value
                for r in self._client().query_instant(UP_METRIC)
            }
        except PrometheusError as e:
            up = None
            lines.append(f"Prometheus could not report the reader's targets: {e}")
        if up is not None:
            for node in sorted(nodes):
                if node not in up:
                    lines.append(
                        f"  {node}: Prometheus has no {UP_METRIC} sample; it is not "
                        f"scraping {self.container_name}:{EXPORTER_PORT}"
                    )
                elif up[node] == 0:
                    lines.append(
                        f"  {node}: the reader cannot find the node's container process "
                        "(not running, or restarted with a new ID)"
                    )
                else:
                    lines.append(f"  {node}: the reader sees it; its fabric ports may be absent")
        state = _docker(
            ["inspect", "-f", "{{.State.Status}} (exit {{.State.ExitCode}})", self.container_name]
        )
        lines.append(
            f"{self.container_name}: {state.stdout.strip() or state.stderr.strip() or 'unknown'}"
        )
        logs = _docker(["logs", "--tail", "30", self.container_name])
        lines.append(f"Recent {self.container_name} logs:\n{(logs.stdout + logs.stderr).strip()}")
        return "\n".join(lines)
