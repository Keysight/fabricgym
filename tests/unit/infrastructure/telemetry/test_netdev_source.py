"""The netdev telemetry source: the kernel-counter reader for containerlab nodes."""

from __future__ import annotations

import json
import subprocess
from itertools import pairwise
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from fabricgym._application.exceptions import TelemetryError
from fabricgym._config.installation import identity as identity_module
from fabricgym._config.installation.identity import identity_of
from fabricgym._domain.fabric.deployed import (
    DeployedInterface,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.telemetry import TelemetryStackManager
from fabricgym._infrastructure.telemetry.netdev_source import (
    NETDEV_METRICS,
    NetdevSource,
    docker_run_args,
    netdev_container_name,
    netdev_image_tag,
    netdev_targets,
    stop_netdev,
    write_netdev_scrape_config,
)

SOURCE_MODULE = "fabricgym._infrastructure.telemetry.netdev_source"

SEVEN = (
    "fabricgym_iface_in_octets",
    "fabricgym_iface_out_octets",
    "fabricgym_iface_in_errors",
    "fabricgym_iface_out_errors",
    "fabricgym_iface_in_discards",
    "fabricgym_iface_out_discards",
    "fabricgym_iface_in_multicast_pkts",
)


def _node(name: str, kind: str, ports: list[str]) -> DeployedNode:
    return DeployedNode(
        name=name,
        role=NodeRole.LEAF,
        tier=1,
        profile="test",
        kind=kind,
        nos_version="latest",
        fabric_ip="10.0.0.1",
        control_address="172.20.0.2",
        interfaces=[DeployedInterface(name=p, peer="peer", peer_port="eth9") for p in ports],
        executor=ExecutorConfig.model_validate(
            {"type": "docker", "container_id": f"clab-lab-{name}"}
        ),
    )


def _topology(nodes: list[DeployedNode], endpoints: dict) -> DeployedTopology:
    return DeployedTopology(
        name="lab",
        state=DeploymentState.DEPLOYED,
        platform="containerlab",
        deployer="containerlab",
        nodes=nodes,
        links=[],
        measured_bandwidth_gbps=None,
        platform_stash={
            "containerlab": {"lab_name": "lab", "containers": [], "endpoints": endpoints}
        },
    )


def _identity(tmp_path: Path):
    return identity_of(tmp_path / "home" / "bob" / ".fabricgym", user="bob")


def _source(tmp_path: Path, exporter_dir: Path | None = None) -> NetdevSource:
    return NetdevSource(
        project_dir=tmp_path / "telemetry",
        prometheus_url="http://prom:9090",
        scrape_interval_s=1,
        identity=_identity(tmp_path),
        exporter_dir=exporter_dir,
    )


def test_netdev_targets_use_clab_endpoint_names():
    leaf = _node("leaf1", "sonic-vs", ["Ethernet0", "Ethernet4"])
    host = _node("host1", "linux", ["eth1"])
    topology = _topology(
        [leaf, host], endpoints={"leaf1": {"Ethernet0": "eth1", "Ethernet4": "eth2"}}
    )

    assert netdev_targets([leaf, host], topology) == [
        {
            "node": "leaf1",
            "container_id": "clab-lab-leaf1",
            "ports": {"eth1": "Ethernet0", "eth2": "Ethernet4"},
        },
        {"node": "host1", "container_id": "clab-lab-host1", "ports": {"eth1": "eth1"}},
    ]


def test_netdev_targets_cover_only_the_nodes_asked_for():
    leaf = _node("leaf1", "linux", ["eth1"])
    spine = _node("spine1", "linux", ["eth1"])
    targets = netdev_targets([spine], _topology([leaf, spine], endpoints={}))
    assert [t["node"] for t in targets] == ["spine1"]


def test_netdev_container_name_is_per_installation(tmp_path, monkeypatch):
    monkeypatch.setattr(identity_module, "installation_id", lambda _bootstrap: "4ec5cc2e")
    assert netdev_container_name(_identity(tmp_path)) == "fabricgym-netdev-4ec5cc2e"


def test_image_tag_changes_when_a_file_changes(tmp_path):
    exporter = tmp_path / "netdev-exporter"
    exporter.mkdir()
    (exporter / "Dockerfile").write_text("FROM python:3.13.9-slim-bookworm\n")
    (exporter / "netdev_exporter.py").write_text("print('v1')\n")

    first = netdev_image_tag(exporter)
    repo, _, digest = first.partition(":")
    assert repo == "fabricgym-netdev-exporter"
    assert len(digest) == 12 and int(digest, 16) >= 0

    (exporter / "__pycache__").mkdir()
    (exporter / "__pycache__" / "netdev_exporter.cpython-313.pyc").write_bytes(b"\0junk")
    assert netdev_image_tag(exporter) == first  # bytecode is not part of the image

    (exporter / "netdev_exporter.py").write_text("print('v2')\n")
    assert netdev_image_tag(exporter) != first


def test_image_tag_covers_file_names_not_just_contents(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for d, name in ((a, "one.py"), (b, "two.py")):
        d.mkdir()
        (d / name).write_text("same\n")
    assert netdev_image_tag(a) != netdev_image_tag(b)


def test_docker_run_args(tmp_path):
    ident = _identity(tmp_path)
    config = json.dumps({"targets": []})
    args = docker_run_args(
        name="fabricgym-netdev-abcd1234",
        image="fabricgym-netdev-exporter:0123456789ab",
        network="fabricgym-abcd1234_default",
        label_args=ident.docker_label_args(component="netdev-reader", run="/r/marker"),
        config_json=config,
    )

    assert args[:2] == ["run", "-d"]
    assert args[-1] == "fabricgym-netdev-exporter:0123456789ab"
    pairs = list(pairwise(args))
    assert ("--name", "fabricgym-netdev-abcd1234") in pairs
    assert ("--pid", "host") in pairs
    assert ("--network", "fabricgym-abcd1234_default") in pairs
    assert ("-e", f"NETDEV_CONFIG={config}") in pairs
    assert "--read-only" in args
    labels = {v for k, v in pairs if k == "--label"}
    assert f"fabricgym.bootstrap={ident.bootstrap_dir}" in labels
    assert f"fabricgym.installation={ident.id8}" in labels
    assert "fabricgym.component=netdev-reader" in labels
    assert "fabricgym.run=/r/marker" in labels
    assert ("--network", "host") not in pairs
    assert "--privileged" not in args
    assert not any("docker.sock" in a for a in args)
    assert not any(a in ("-v", "--volume", "--mount") for a in args)


def test_scrape_job_targets_container_by_name(tmp_path):
    path = write_netdev_scrape_config(
        tmp_path, container_name="fabricgym-netdev-abcd1234", interval_s=1
    )
    assert path == tmp_path / "prometheus" / "scrape.d" / "netdev.yml"
    (job,) = yaml.safe_load(path.read_text())["scrape_configs"]
    assert job["job_name"] == "netdev"
    assert job["scrape_interval"] == "1s"
    assert job["scrape_timeout"] == "1s"
    assert job["static_configs"] == [{"targets": ["fabricgym-netdev-abcd1234:9117"]}]


def test_catalog_is_the_seven_netdev_metrics(tmp_path):
    assert tuple(NETDEV_METRICS) == SEVEN
    assert tuple(_source(tmp_path).metric_catalog) == SEVEN


def test_freshness_reads_the_seven_families_by_node_label(tmp_path):
    with patch(f"{SOURCE_MODULE}.freshness.fresh_nodes", return_value={"leaf1", "x"}) as fresh:
        assert _source(tmp_path).fresh_nodes(["leaf1", "leaf2"]) == {"leaf1"}
    _client, regex, label, _budget = fresh.call_args.args
    assert label == "node"
    assert set(regex.split("|")) == set(SEVEN)  # never the target_up health gauge
    assert fresh.call_args.kwargs == {"strict": False}


def test_strict_freshness_reaches_the_query(tmp_path):
    with patch(f"{SOURCE_MODULE}.freshness.fresh_nodes", return_value={"leaf1"}) as fresh:
        assert _source(tmp_path).fresh_nodes(["leaf1"], strict=True) == {"leaf1"}
    assert fresh.call_args.kwargs == {"strict": True}


def test_recorded_reads_the_seven_families_by_node_label(tmp_path):
    with patch(f"{SOURCE_MODULE}.freshness.recorded_nodes", return_value={"leaf1", "x"}) as rec:
        assert _source(tmp_path).recorded_nodes(["leaf1", "leaf2"], 0, 60_000) == {"leaf1"}
    _client, regex, label, start, end = rec.call_args.args
    assert (label, start, end) == ("node", 0, 60_000)
    assert set(regex.split("|")) == set(SEVEN)


class FakeNetdevDocker:
    """`docker` as the netdev source drives it: inspect, network, image, build, run, rm."""

    def __init__(
        self,
        *,
        containers: dict[str, str],
        networks: set[str],
        images: set[str] = frozenset(),  # type: ignore[assignment]
        existing: dict[str, dict] | None = None,
    ) -> None:
        self.containers = containers  # name -> full id
        self.networks = networks
        self.images = set(images)
        self.existing = dict(existing or {})  # name -> labels, for the reader itself
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        ok = subprocess.CompletedProcess(args, 0, "", "")
        if args[:2] == ["container", "inspect"]:
            body, missing = [], []
            for ref in args[2:]:
                if ref in self.containers:
                    body.append({"Name": f"/{ref}", "Id": self.containers[ref], "Config": {}})
                elif ref in self.existing:
                    body.append(
                        {
                            "Name": f"/{ref}",
                            "Id": f"id-{ref}",
                            "Config": {"Labels": self.existing[ref]},
                        }
                    )
                else:
                    missing.append(ref)
            err = "".join(f"Error: No such container: {r}\n" for r in missing)
            return subprocess.CompletedProcess(args, 1 if missing else 0, json.dumps(body), err)
        if args[:2] == ["network", "inspect"]:
            found = args[2] in self.networks
            return subprocess.CompletedProcess(
                args, 0 if found else 1, "", "" if found else f"Error: No such network: {args[2]}"
            )
        if args[:2] == ["image", "inspect"]:
            return subprocess.CompletedProcess(args, 0 if args[2] in self.images else 1, "", "")
        if args[0] == "build":
            self.images.add(args[args.index("-t") + 1])
            return ok
        if args[:2] == ["rm", "-f"]:
            self.existing = {n: lb for n, lb in self.existing.items() if f"id-{n}" != args[2]}
            return ok
        if args[:2] == ["run", "-d"]:
            return ok
        raise AssertionError(f"unexpected docker call {args!r}")

    def ran(self) -> list[str]:
        (run,) = [c for c in self.calls if c[:2] == ["run", "-d"]]
        return run


@pytest.fixture
def exporter_dir(tmp_path):
    d = tmp_path / "netdev-exporter"
    d.mkdir()
    (d / "Dockerfile").write_text("FROM python:3.13.9-slim-bookworm\n")
    return d


@pytest.fixture
def stack_project(tmp_path):
    project = tmp_path / "telemetry"
    project.mkdir()
    (project / "docker-compose.yml").write_text("services: {}\n")
    return project


class _Compose:
    """The stack's Compose manager, as far as the source asks: the project name."""

    def __init__(self, project_dir, identity):
        self.project_name = f"fabricgym-{identity.id8}"


def _start(source, docker, nodes, topology):
    with (
        patch(f"{SOURCE_MODULE}._docker", docker),
        patch("fabricgym._infrastructure.telemetry.docker_manager.DockerComposeManager", _Compose),
        patch(f"{SOURCE_MODULE}.reload_prometheus") as reload,
        patch(f"{SOURCE_MODULE}.verify_scrape_interval") as verify,
    ):
        source.start(nodes, topology)
    return reload, verify


def test_start_builds_runs_and_points_prometheus_at_the_reader(
    tmp_path, exporter_dir, stack_project
):
    source = _source(tmp_path, exporter_dir)
    ident = _identity(tmp_path)
    leaf = _node("leaf1", "sonic-vs", ["Ethernet0"])
    topology = _topology([leaf], endpoints={"leaf1": {"Ethernet0": "eth1"}})
    full_id = "f" * 64
    docker = FakeNetdevDocker(
        containers={"clab-lab-leaf1": full_id}, networks={f"fabricgym-{ident.id8}_default"}
    )

    reload, verify = _start(source, docker, [leaf], topology)

    tag = netdev_image_tag(exporter_dir)
    assert ["build", "-t", tag, str(exporter_dir)] in docker.calls
    run = docker.ran()
    assert run[-1] == tag
    pairs = list(pairwise(run))
    assert ("--name", f"fabricgym-netdev-{ident.id8}") in pairs
    assert ("--network", f"fabricgym-{ident.id8}_default") in pairs
    config = json.loads(dict(pairs)["-e"].removeprefix("NETDEV_CONFIG="))
    assert config == {
        "targets": [{"node": "leaf1", "container_id": full_id, "ports": {"eth1": "Ethernet0"}}]
    }
    scrape = stack_project / "prometheus" / "scrape.d" / "netdev.yml"
    assert f"fabricgym-netdev-{ident.id8}:9117" in scrape.read_text()
    reload.assert_called_once_with("http://prom:9090")
    verify.assert_called_once_with("http://prom:9090", 1, scrape, job="netdev")


def test_start_reuses_an_image_already_built(tmp_path, exporter_dir, stack_project):
    ident = _identity(tmp_path)
    leaf = _node("leaf1", "linux", ["eth1"])
    docker = FakeNetdevDocker(
        containers={"clab-lab-leaf1": "a" * 64},
        networks={f"fabricgym-{ident.id8}_default"},
        images={netdev_image_tag(exporter_dir)},
    )
    _start(_source(tmp_path, exporter_dir), docker, [leaf], _topology([leaf], {}))
    assert not [c for c in docker.calls if c[0] == "build"]


def test_start_replaces_this_installations_leftover_reader(tmp_path, exporter_dir, stack_project):
    ident = _identity(tmp_path)
    name = f"fabricgym-netdev-{ident.id8}"
    leaf = _node("leaf1", "linux", ["eth1"])
    docker = FakeNetdevDocker(
        containers={"clab-lab-leaf1": "a" * 64},
        networks={f"fabricgym-{ident.id8}_default"},
        existing={name: ident.labels(component="netdev-reader")},
    )
    _start(_source(tmp_path, exporter_dir), docker, [leaf], _topology([leaf], {}))
    rm = docker.calls.index(["rm", "-f", f"id-{name}"])
    assert rm < docker.calls.index(docker.ran())


def test_start_fails_naming_the_missing_network(tmp_path, exporter_dir, stack_project):
    ident = _identity(tmp_path)
    leaf = _node("leaf1", "linux", ["eth1"])
    docker = FakeNetdevDocker(containers={"clab-lab-leaf1": "a" * 64}, networks=set())
    with pytest.raises(TelemetryError, match=f"fabricgym-{ident.id8}_default"):
        _start(_source(tmp_path, exporter_dir), docker, [leaf], _topology([leaf], {}))
    assert not [c for c in docker.calls if c[:2] == ["run", "-d"]]


def test_start_fails_naming_a_node_without_a_container(tmp_path, exporter_dir, stack_project):
    ident = _identity(tmp_path)
    leaf = _node("leaf1", "linux", ["eth1"])
    spine = _node("spine1", "linux", ["eth1"])
    docker = FakeNetdevDocker(
        containers={"clab-lab-leaf1": "a" * 64}, networks={f"fabricgym-{ident.id8}_default"}
    )
    with pytest.raises(TelemetryError, match="spine1"):
        _start(_source(tmp_path, exporter_dir), docker, [leaf, spine], _topology([leaf, spine], {}))
    assert not [c for c in docker.calls if c[:2] == ["run", "-d"]]


def test_stop_removes_the_reader_and_its_scrape_job(tmp_path, stack_project):
    ident = _identity(tmp_path)
    name = f"fabricgym-netdev-{ident.id8}"
    scrape = write_netdev_scrape_config(stack_project, container_name=name, interval_s=1)
    docker = FakeNetdevDocker(
        containers={}, networks=set(), existing={name: ident.labels(component="netdev-reader")}
    )
    with (
        patch(f"{SOURCE_MODULE}._docker", docker),
        patch(f"{SOURCE_MODULE}.reload_prometheus") as reload,
    ):
        _source(tmp_path).stop()
    assert ["rm", "-f", f"id-{name}"] in docker.calls
    assert not scrape.exists()
    reload.assert_called_once_with("http://prom:9090")


def test_stop_leaves_a_same_named_container_another_installation_labelled(tmp_path, stack_project):
    ident = _identity(tmp_path)
    other = identity_of(tmp_path / "home" / "eve" / ".fabricgym", user="eve")
    name = f"fabricgym-netdev-{ident.id8}"
    docker = FakeNetdevDocker(
        containers={}, networks=set(), existing={name: other.labels(component="netdev-reader")}
    )
    with patch(f"{SOURCE_MODULE}._docker", docker):
        assert stop_netdev(stack_project, ident) == []
    assert not [c for c in docker.calls if c[0] == "rm"]


def test_stop_with_nothing_running_removes_nothing(tmp_path, stack_project):
    docker = FakeNetdevDocker(containers={}, networks=set())
    with patch(f"{SOURCE_MODULE}._docker", docker):
        assert stop_netdev(stack_project, _identity(tmp_path)) == []


def test_diagnosis_names_the_nodes_target_state_and_reader_logs(tmp_path):
    from fabricgym._infrastructure.telemetry.prometheus import InstantResult

    up = [
        InstantResult(metric={"node": "leaf1"}, value=(0.0, "1")),
        InstantResult(metric={"node": "leaf2"}, value=(0.0, "0")),
    ]

    def docker(args):
        if args[0] == "logs":
            return subprocess.CompletedProcess(args, 0, "reader log line\n", "")
        return subprocess.CompletedProcess(args, 0, "exited 1\n", "")

    with (
        patch(f"{SOURCE_MODULE}.PrometheusClient.query_instant", return_value=up),
        patch(f"{SOURCE_MODULE}._docker", docker),
    ):
        text = _source(tmp_path).diagnose(["leaf2"])
    assert "leaf2" in text
    assert "cannot find" in text  # leaf2's target is down: no container PID found
    assert "reader log line" in text


def test_the_managed_stack_serves_netdev(tmp_path):
    sources = TelemetryStackManager(project_dir=tmp_path).node_sources(["gnmi", "netdev"])
    assert [s.name for s in sources] == ["gnmi", "netdev"]
    assert isinstance(sources[1], NetdevSource)
