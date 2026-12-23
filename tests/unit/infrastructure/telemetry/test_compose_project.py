"""The managed telemetry stack is this installation's own Compose project.

Without ``-p``, Compose names a project after the compose file's directory, so
every workspace's stack was project ``telemetry`` and ``telemetry stop`` from
one workspace stopped another's (docs/site/contributing/design/installation.md#telemetry-ownership). Now every
call passes ``-p fabricgym-<id8>`` and the services carry the installation's
labels. A stack still running under ``telemetry`` from this workspace (its
``com.docker.compose.project.working_dir`` is this directory) is adopted until
its first ``down``; one from anywhere else is refused, never stopped. The host
is a fake Docker (tests/unit/fake_docker.py) that fails a compose call without
``-p`` and any removal the test did not allow.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from fabricgym._application.exceptions import TelemetryError
from fabricgym._config.installation.identity import (
    InstallationIdentity,
    current_identity,
    identity_of,
)
from fabricgym._infrastructure.telemetry import TelemetryStackManager
from fabricgym._infrastructure.telemetry.docker_manager import (
    LEGACY_PROJECT,
    DockerComposeManager,
)
from tests.unit.fake_docker import FakeContainer, FakeDocker

REPO_COMPOSE = Path(__file__).parents[4] / "telemetry" / "docker-compose.yml"
WORKING_DIR = "com.docker.compose.project.working_dir"


@pytest.fixture
def me() -> InstallationIdentity:
    return current_identity()


@pytest.fixture
def other(tmp_path: Path) -> InstallationIdentity:
    return identity_of(tmp_path / "home" / "bob" / ".fabricgym", user="bob")


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    path = tmp_path / "workspace" / "telemetry"
    (path / "prometheus").mkdir(parents=True)
    (path / "docker-compose.yml").write_text("services:\n  prometheus: {image: prom}\n")
    return path.resolve()


def _service(project: str, service: str, working_dir: Path, **labels: str) -> FakeContainer:
    return FakeContainer(
        name=f"{project}-{service}-1",
        labels={
            "com.docker.compose.project": project,
            "com.docker.compose.service": service,
            WORKING_DIR: str(working_dir),
            **labels,
        },
    )


def _projects(docker: FakeDocker) -> list[str]:
    return [c[c.index("-p") + 1] for c in docker.compose_calls]


def test_the_project_is_named_for_the_installation(monkeypatch, project_dir, me):
    FakeDocker.of([]).install(monkeypatch)
    assert DockerComposeManager(project_dir).project_name == f"fabricgym-{me.id8}"


def test_every_compose_call_names_the_project(monkeypatch, project_dir, me):
    docker = FakeDocker.of([]).install(monkeypatch)
    manager = DockerComposeManager(project_dir)
    manager.up()
    manager.ps()
    manager.restart()
    docker.removable = {c.name for c in docker.containers}
    manager.down()
    assert _projects(docker) == [f"fabricgym-{me.id8}"] * 4


def test_up_labels_the_services_with_the_installation(monkeypatch, project_dir, me):
    docker = FakeDocker.of([]).install(monkeypatch)
    DockerComposeManager(project_dir).up()
    assert docker.started
    for container in docker.started:
        assert me.label_owner(container.labels).value == "mine"
        assert container.labels["fabricgym.user"] == me.user
        assert container.labels["fabricgym.installation"] == me.id8


def test_the_managed_compose_file_labels_every_service():
    """The labels reach the containers only if each service interpolates them."""
    services = yaml.safe_load(REPO_COMPOSE.read_text())["services"]
    for name, service in services.items():
        labels = service.get("labels") or {}
        assert labels.get("fabricgym.bootstrap") == "${FABRICGYM_LABEL_BOOTSTRAP:-}", name
        assert labels.get("fabricgym.user") == "${FABRICGYM_LABEL_USER:-}", name
        assert labels.get("fabricgym.installation") == "${FABRICGYM_LABEL_INSTALLATION:-}", name


def test_my_legacy_stack_is_reported_under_its_old_project(monkeypatch, project_dir):
    legacy = [
        _service(LEGACY_PROJECT, s, project_dir) for s in ("prometheus", "fabricgym_exporter")
    ]
    docker = FakeDocker.of(legacy).install(monkeypatch)
    manager = DockerComposeManager(project_dir)
    assert manager.project_name == LEGACY_PROJECT
    assert manager.is_running()
    assert _projects(docker) == [LEGACY_PROJECT]


def test_the_first_down_after_the_upgrade_stops_my_legacy_stack(monkeypatch, project_dir, me):
    legacy = [
        _service(LEGACY_PROJECT, s, project_dir) for s in ("prometheus", "fabricgym_exporter")
    ]
    docker = FakeDocker.of(legacy, removable={c.name for c in legacy}).install(monkeypatch)
    manager = DockerComposeManager(project_dir)
    manager.down()
    assert sorted(docker.removed) == sorted(c.name for c in legacy)
    manager.up()
    assert _projects(docker) == [LEGACY_PROJECT, f"fabricgym-{me.id8}"]


def test_another_workspaces_legacy_stack_is_never_mine(monkeypatch, project_dir, me, tmp_path):
    theirs = [_service(LEGACY_PROJECT, "prometheus", tmp_path / "elsewhere" / "telemetry")]
    docker = FakeDocker.of(theirs).install(monkeypatch)
    manager = DockerComposeManager(project_dir)
    assert manager.project_name == f"fabricgym-{me.id8}"
    manager.down()
    assert docker.removed == []
    assert not manager.is_running()


def test_ensure_running_refuses_another_workspaces_legacy_stack(monkeypatch, project_dir, tmp_path):
    theirs = [_service(LEGACY_PROJECT, "prometheus", tmp_path / "elsewhere" / "telemetry")]
    docker = FakeDocker.of(theirs).install(monkeypatch)
    with pytest.raises(TelemetryError) as err:
        TelemetryStackManager(project_dir).ensure_running()
    message = str(err.value)
    assert "another workspace" in message
    assert LEGACY_PROJECT in message
    assert str(tmp_path / "elsewhere") not in message
    assert docker.started == []
    assert docker.removal_calls == []


def test_ensure_running_refuses_another_installations_stack(
    monkeypatch, project_dir, other, tmp_path
):
    theirs = [
        _service(
            f"fabricgym-{other.id8}", "prometheus", tmp_path / "bob" / "telemetry", **other.labels()
        )
    ]
    docker = FakeDocker.of(theirs).install(monkeypatch)
    with pytest.raises(TelemetryError) as err:
        TelemetryStackManager(project_dir).ensure_running()
    message = str(err.value)
    assert f"fabricgym-{other.id8}" in message
    assert "user bob" in message
    assert str(other.bootstrap_dir) not in message
    assert docker.started == []


def test_fresh_start_refuses_a_foreign_stack_after_stopping_only_mine(
    monkeypatch, project_dir, other, me, tmp_path
):
    mine = [_service(f"fabricgym-{me.id8}", "prometheus", project_dir, **me.labels())]
    mine[0].running = False
    theirs = [
        _service(
            f"fabricgym-{other.id8}", "prometheus", tmp_path / "bob" / "telemetry", **other.labels()
        )
    ]
    docker = FakeDocker.of(mine + theirs, removable={mine[0].name}).install(monkeypatch)
    with pytest.raises(TelemetryError, match="user bob"):
        TelemetryStackManager(project_dir).ensure_running(fresh_start=True)
    assert docker.removed == [mine[0].name]
    assert docker.started == []


def test_an_exited_foreign_stack_does_not_block(monkeypatch, project_dir, other, me, tmp_path):
    stopped = _service(
        f"fabricgym-{other.id8}", "prometheus", tmp_path / "bob" / "telemetry", **other.labels()
    )
    stopped.running = False
    docker = FakeDocker.of([stopped]).install(monkeypatch)
    assert TelemetryStackManager(project_dir).ensure_running() is True
    assert {c.labels["com.docker.compose.project"] for c in docker.started} == {
        f"fabricgym-{me.id8}"
    }


def test_ensure_running_leaves_my_running_stack_alone(monkeypatch, project_dir, me):
    mine = [_service(f"fabricgym-{me.id8}", "prometheus", project_dir, **me.labels())]
    docker = FakeDocker.of(mine).install(monkeypatch)
    assert TelemetryStackManager(project_dir).ensure_running() is False
    assert docker.started == []


def test_the_attached_stack_is_never_stopped(monkeypatch, project_dir, tmp_path):
    attached = [_service("attached", "prometheus", tmp_path / "srv" / "attached")]
    docker = FakeDocker.of(attached).install(monkeypatch)
    DockerComposeManager(project_dir).down(remove_volumes=True)
    assert docker.removed == []


def test_the_scrape_config_message_no_longer_points_at_a_shared_project():
    """telemetry stop now reaches only this installation's project, and the
    message says what to do when the running Prometheus is someone else's."""
    from unittest.mock import patch

    from fabricgym._infrastructure.telemetry import ScrapeConfigNotLoaded
    from fabricgym._infrastructure.telemetry.gnmi_source import verify_scrape_interval

    with (
        patch("fabricgym._infrastructure.telemetry.prometheus.PrometheusClient") as client,
        patch("fabricgym._infrastructure.telemetry.gnmi_source._SCRAPE_APPLY_TIMEOUT_S", 0.0),
    ):
        client.return_value.scrape_intervals.return_value = {}
        with pytest.raises(ScrapeConfigNotLoaded) as err:
            verify_scrape_interval(
                "http://localhost:9090", 1, Path("telemetry/prometheus/scrape.d/gnmic.yml")
            )
    message = str(err.value)
    assert "fabricgym telemetry status" in message
    assert "another installation" in message
