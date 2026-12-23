"""The netdev source against real Docker, containerlab and Prometheus.

Deploys the init scaffold's Linux clos at its smallest (one spine, one leaf,
one host), starts the netdev reader for all three nodes, and checks that
Prometheus scrapes each node's kernel counters by name over the Compose
network. Then stops it and checks the reader is gone.

The Prometheus is the test's own: a Compose project ``fabricgym-<id8>`` for a
throwaway installation identity, holding only Prometheus on a free loopback
port. The installation's real stack (fixed port 9090) is neither needed nor
touched, so the test runs beside a live one.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.request
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from typer.testing import CliRunner

from fabricgym._config.installation.identity import InstallationIdentity, identity_of
from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._infrastructure.telemetry.netdev_source import (
    NetdevSource,
    netdev_container_name,
)
from fabricgym._infrastructure.telemetry.prometheus import PrometheusClient

pytestmark = pytest.mark.integration

PROMETHEUS_IMAGE = "prom/prometheus:v3.16.0"
WAIT_S = 30.0
# Read before the per-test installation empties HOME: the Docker CLI finds its
# compose plugin and context through it.
_DOCKER_CONFIG = os.environ.get("DOCKER_CONFIG") or str(Path.home() / ".docker")


@pytest.fixture(autouse=True)
def _docker_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOCKER_CONFIG", _DOCKER_CONFIG)


def _docker_ready() -> bool:
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], capture_output=True, check=False).returncode == 0


requires_docker = pytest.mark.skipif(not _docker_ready(), reason="needs a running Docker")


@dataclass
class Stack:
    project_dir: Path
    url: str
    identity: InstallationIdentity


def _compose(project: str, compose_file: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "compose", "-p", project, "-f", str(compose_file), *args],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    identity = identity_of(tmp_path / "bootstrap", user="netdev-it")
    project_dir = tmp_path / "telemetry"
    (project_dir / "prometheus" / "scrape.d").mkdir(parents=True)
    (project_dir / "prometheus" / "prometheus.yml").write_text(
        "global:\n  scrape_interval: 15s\n"
        "scrape_config_files:\n  - /etc/prometheus/scrape.d/*.yml\n"
    )
    labels = "".join(f"      {k}: '{v}'\n" for k, v in identity.labels().items())
    compose_file = project_dir / "docker-compose.yml"
    compose_file.write_text(
        "services:\n"
        "  prometheus:\n"
        f"    image: {PROMETHEUS_IMAGE}\n"
        "    command: ['--config.file=/etc/prometheus/prometheus.yml', '--web.enable-lifecycle']\n"
        "    ports: ['127.0.0.1::9090']\n"
        "    labels:\n"
        f"{labels}"
        "    volumes:\n"
        "      - ./prometheus/prometheus.yml:/etc/prometheus/prometheus.yml:ro\n"
        "      - ./prometheus/scrape.d:/etc/prometheus/scrape.d:ro\n"
    )
    project = f"fabricgym-{identity.id8}"
    try:
        up = _compose(project, compose_file, "up", "-d")
        assert up.returncode == 0, up.stderr
        port = _compose(project, compose_file, "port", "prometheus", "9090").stdout.strip()
        url = f"http://{port}"
        deadline = time.monotonic() + WAIT_S
        while True:
            try:
                with urllib.request.urlopen(f"{url}/-/ready", timeout=2):
                    break
            except OSError:
                assert time.monotonic() < deadline, f"Prometheus at {url} never became ready"
                time.sleep(0.5)
        yield Stack(project_dir, url, identity)
    finally:
        _compose(project, compose_file, "down", "-v")


@pytest.fixture
def lab(tmp_path: Path) -> Iterator[tuple[BoundTopology, object]]:
    """The scaffold's Linux clos, one of each tier, deployed; destroyed after."""
    from fabricgym._cli.fabric import _load_deployer, _render_fabric_scaffold, fabric_app
    from fabricgym._infrastructure.fabric.deployers import DEPLOYERS

    name = f"ndit{uuid.uuid4().hex[:6]}"
    spec = tmp_path / f"{name}.yaml"
    size = {"spines": 1, "leaves": 1, "hosts_per_leaf": 1}
    hint = DEPLOYERS["containerlab"]
    spec.write_text(_render_fabric_scaffold(name, "clos", size, "containerlab", hint=hint))
    out = tmp_path / f"{name}.bound.yaml"
    built = CliRunner().invoke(fabric_app, ["build", str(spec), "--output", str(out)])
    assert built.exit_code == 0, f"{built.output}\n{built.exception}"
    bound = BoundTopology.load_yaml(out)
    deployer = _load_deployer(bound.platform)
    deployed = None
    try:
        deployed = deployer.deploy(bound)
        yield deployed, deployer
    finally:
        if deployed is not None:
            deployer.destroy(deployed, reason="test")
        else:
            # A deploy that failed part way can leave containers behind.
            leftover = subprocess.run(
                ["docker", "ps", "-aq", "--filter", f"label=containerlab={name}"],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.split()
            if leftover:
                subprocess.run(["docker", "rm", "-f", *leftover], check=False)


def _in_octets_by_node(client: PrometheusClient) -> dict[str, list[str]]:
    by_node: dict[str, list[str]] = {}
    for r in client.query_instant("fabricgym_iface_in_octets"):
        by_node.setdefault(r.metric["node"], []).append(r.metric["interface"])
    return by_node


@requires_docker
def test_netdev_collects_every_node_of_a_linux_clos(stack: Stack, lab) -> None:
    deployed, _deployer = lab
    names = sorted(n.name for n in deployed.nodes)
    assert len(names) == 3
    assert all(n.telemetry == ["netdev"] for n in deployed.nodes)

    source = NetdevSource(
        project_dir=stack.project_dir,
        prometheus_url=stack.url,
        scrape_interval_s=1,
        identity=stack.identity,
    )
    reader = netdev_container_name(stack.identity)
    client = PrometheusClient(url=stack.url)
    try:
        source.start(deployed.nodes, deployed)

        deadline = time.monotonic() + WAIT_S
        seen: dict[str, list[str]] = {}
        while time.monotonic() < deadline:
            seen = _in_octets_by_node(client)
            if sorted(seen) == names:
                break
            time.sleep(1)
        print(f"fabricgym_iface_in_octets by node: {json.dumps(seen, sort_keys=True)}")
        assert sorted(seen) == names
        expected_ports = {n.name: sorted(i.name for i in n.interfaces) for n in deployed.nodes}
        assert {node: sorted(ports) for node, ports in seen.items()} == expected_ports
        assert source.fresh_nodes(names) == set(names)
    finally:
        source.stop()

    gone = subprocess.run(
        ["docker", "container", "inspect", reader], capture_output=True, text=True, check=False
    )
    assert gone.returncode != 0, f"{reader} is still there after stop"
    assert not (stack.project_dir / "prometheus" / "scrape.d" / "netdev.yml").exists()
