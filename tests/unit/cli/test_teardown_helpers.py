"""Shared teardown helpers: detection and cleanup of telemetry, the gNMI
collector and port forwards."""

import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from fabricgym._cli import _teardown_helpers as helpers
from fabricgym._config.installation.identity import current_identity, identity_of
from tests.unit.fake_docker import FakeContainer, FakeDocker

pytestmark = pytest.mark.unit


def test_helpers_are_importable_from_teardown_helpers_module():
    from fabricgym._cli._teardown_helpers import (
        cleanup_port_forwards,
        cleanup_telemetry,
        detect_port_forwards,
        detect_telemetry,
    )

    assert callable(detect_telemetry)
    assert callable(cleanup_telemetry)
    assert callable(detect_port_forwards)
    assert callable(cleanup_port_forwards)


# ---------------------------------------------------------------------------
# Detection and cleanup behaviour. Docker is the fake in tests/unit/fake_docker.py
# (or a broken Docker built on it); processes are a fake ``os.kill`` table;
# state and pid files are the test installation's own, under tmp.
# ---------------------------------------------------------------------------


_PROJECT = "com.docker.compose.project"
_SERVICE = "com.docker.compose.service"


@pytest.fixture
def out(monkeypatch):
    """The helpers' console output, without log lines.

    Replaces the helpers' rich console rather than capturing stdout, where
    structlog writes too.
    """
    from io import StringIO

    from rich.console import Console

    buffer = StringIO()
    monkeypatch.setattr(helpers, "console", Console(file=buffer, width=500, color_system=None))
    return buffer


def _printed(buffer) -> list[str]:
    return [line.strip() for line in buffer.getvalue().splitlines() if line.strip()]


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "telemetry"
    project.mkdir()
    (project / "docker-compose.yml").write_text("services: {}\n")
    return project


def _stack(*services: str, running: bool = True) -> list[FakeContainer]:
    project = f"fabricgym-{current_identity().id8}"
    return [
        FakeContainer(f"{project}-{s}-1", {_PROJECT: project, _SERVICE: s}, running=running)
        for s in services
    ]


class BrokenDocker:
    """A Docker whose daemon is unreachable: ``docker compose version`` still
    answers (it is client-side), every other command exits 1."""

    def __init__(self):
        self.calls: list[list[str]] = []

    def __call__(self, cmd, *args, **kwargs):
        tokens = [str(t) for t in cmd]
        self.calls.append(tokens)
        if tokens[:3] == ["docker", "compose", "version"]:
            return subprocess.CompletedProcess(tokens, 0, "Docker Compose version v2.30.0", "")
        result = subprocess.CompletedProcess(
            tokens, 1, "", "Cannot connect to the Docker daemon at unix:///var/run/docker.sock"
        )
        if kwargs.get("check"):
            raise subprocess.CalledProcessError(1, tokens, "", result.stderr)
        return result


def _no_docker(*_a, **_kw):
    raise FileNotFoundError(2, "No such file or directory", "docker")


class TestTelemetry:
    def test_detect_lists_this_installations_services(self, tmp_path, monkeypatch):
        FakeDocker.of(_stack("prometheus", "fabricgym_exporter")).install(monkeypatch)
        found = helpers.detect_telemetry(_project(tmp_path))
        assert sorted((s["Service"], s["State"]) for s in found) == [
            ("fabricgym_exporter", "running"),
            ("prometheus", "running"),
        ]

    def test_detect_ignores_another_installations_stack(self, tmp_path, monkeypatch):
        theirs = FakeContainer(
            "fabricgym-0000beef-prometheus-1",
            {_PROJECT: "fabricgym-0000beef", _SERVICE: "prometheus"},
        )
        FakeDocker.of([theirs]).install(monkeypatch)
        assert helpers.detect_telemetry(_project(tmp_path)) == []

    def test_detect_defaults_to_the_workspace_telemetry_dir(self, monkeypatch):
        from fabricgym._config.installation.api import current

        docker = FakeDocker.of(_stack("prometheus")).install(monkeypatch)
        assert [s["Service"] for s in helpers.detect_telemetry()] == ["prometheus"]
        (ps,) = [c for c in docker.compose_calls if "ps" in c]
        compose_file = ps[ps.index("-f") + 1]
        assert (
            Path(compose_file)
            == (current().workspace / "telemetry" / "docker-compose.yml").resolve()
        )

    def test_detect_without_a_compose_file_is_nothing(self, tmp_path, monkeypatch):
        docker = FakeDocker.of(_stack("prometheus")).install(monkeypatch)
        assert helpers.detect_telemetry(tmp_path) == []
        assert docker.calls == []

    def test_detect_with_no_docker_binary_is_nothing(self, tmp_path, monkeypatch):
        monkeypatch.setattr(subprocess, "run", _no_docker)
        assert helpers.detect_telemetry(_project(tmp_path)) == []

    def test_detect_with_docker_daemon_down_is_nothing(self, tmp_path, monkeypatch):
        broken = BrokenDocker()
        monkeypatch.setattr(subprocess, "run", broken)
        assert helpers.detect_telemetry(_project(tmp_path)) == []
        assert broken.calls[0][:3] == ["docker", "compose", "version"]
        assert len(broken.calls) > 1  # it got past detection and failed reading Docker

    @pytest.mark.parametrize(("volumes", "flag"), [(False, []), (True, ["-v"])])
    def test_cleanup_brings_the_stack_down(self, tmp_path, monkeypatch, out, volumes, flag):
        stack = _stack("prometheus", "fabricgym_exporter")
        docker = FakeDocker.of(stack, removable={c.name for c in stack}).install(monkeypatch)
        helpers.cleanup_telemetry(_project(tmp_path), remove_volumes=volumes)
        assert sorted(docker.removed) == sorted(c.name for c in stack)
        (down,) = [c for c in docker.compose_calls if "down" in c]
        assert down[down.index("down") + 1 :] == flag
        assert _printed(out) == ["Telemetry stack stopped"]

    def test_cleanup_without_a_compose_file_reports_it(self, tmp_path, monkeypatch, out):
        docker = FakeDocker.of([]).install(monkeypatch)
        helpers.cleanup_telemetry(tmp_path)
        assert docker.removal_calls == []
        assert _printed(out) == [
            f"Failed to stop telemetry: docker-compose.yml not found in {tmp_path}"
        ]

    def test_cleanup_with_no_docker_reports_it(self, tmp_path, monkeypatch, out):
        monkeypatch.setattr(subprocess, "run", _no_docker)
        helpers.cleanup_telemetry(_project(tmp_path))
        (line,) = _printed(out)
        assert line.startswith("Failed to stop telemetry: 'docker compose' not found.")

    def test_cleanup_with_docker_daemon_down_reports_it(self, tmp_path, monkeypatch, out):
        monkeypatch.setattr(subprocess, "run", BrokenDocker())
        helpers.cleanup_telemetry(_project(tmp_path))
        (line,) = _printed(out)
        assert line.startswith("Failed to stop telemetry: ")
        assert "Cannot connect to the Docker daemon" in line
        assert "Telemetry stack stopped" not in line


class TestCollector:
    def _containers(self, tmp_path):
        me = current_identity()
        other = identity_of(tmp_path / "bob" / ".fabricgym", user="bob")
        mine = FakeContainer(f"fabricgym-gnmic-{me.id8}", me.labels(component="gnmi-collector"))
        theirs = FakeContainer(
            f"fabricgym-gnmic-{other.id8}", other.labels(component="gnmi-collector")
        )
        return mine, theirs

    def test_detect_lists_only_this_installations_collector(self, tmp_path, monkeypatch):
        mine, theirs = self._containers(tmp_path)
        docker = FakeDocker.of([mine, theirs]).install(monkeypatch)
        assert helpers.detect_collector(_project(tmp_path)) == [mine.name]
        assert docker.removal_calls == []

    def test_detect_with_no_docker_binary_is_nothing(self, tmp_path, monkeypatch):
        monkeypatch.setattr(subprocess, "run", _no_docker)
        assert helpers.detect_collector(_project(tmp_path)) == []

    def test_cleanup_with_no_docker_binary_reports_and_removes_nothing(
        self, tmp_path, monkeypatch, out
    ):
        monkeypatch.setattr(subprocess, "run", _no_docker)
        assert helpers.cleanup_collector(_project(tmp_path)) == []
        assert "Failed to remove the gNMI collector" in out.getvalue()

    def test_detect_with_docker_daemon_down_is_nothing(self, tmp_path, monkeypatch):
        broken = BrokenDocker()
        monkeypatch.setattr(subprocess, "run", broken)
        assert helpers.detect_collector(_project(tmp_path)) == []
        assert broken.calls[0][:2] == ["docker", "ps"]

    def test_cleanup_removes_mine_and_leaves_theirs(self, tmp_path, monkeypatch, out):
        mine, theirs = self._containers(tmp_path)
        docker = FakeDocker.of([mine, theirs], removable={mine.name}).install(monkeypatch)
        assert helpers.cleanup_collector(_project(tmp_path)) == [mine.name]
        assert docker.removed == [mine.name]
        assert [c.name for c in docker.containers] == [theirs.name]
        assert _printed(out) == [f"Removed gNMI collector {mine.name}"]

    def test_cleanup_with_nothing_to_remove_prints_nothing(self, tmp_path, monkeypatch, out):
        _mine, theirs = self._containers(tmp_path)
        FakeDocker.of([theirs]).install(monkeypatch)
        assert helpers.cleanup_collector(_project(tmp_path)) == []
        assert _printed(out) == []

    def test_cleanup_reports_a_failed_removal(self, tmp_path, monkeypatch, out):
        mine, _theirs = self._containers(tmp_path)
        docker = FakeDocker.of([mine])

        def rm_fails(cmd, *a, **kw):
            if list(cmd[:2]) == ["docker", "rm"]:
                return subprocess.CompletedProcess(cmd, 1, "", "device or resource busy")
            return docker(cmd, *a, **kw)

        monkeypatch.setattr(subprocess, "run", rm_fails)
        assert helpers.cleanup_collector(_project(tmp_path)) == []
        assert _printed(out) == [
            "Failed to remove the gNMI collector: Could not remove gNMI collector "
            f"container '{mine.name}': device or resource busy"
        ]

    def test_cleanup_with_docker_daemon_down_reports_it(self, tmp_path, monkeypatch, out):
        monkeypatch.setattr(subprocess, "run", BrokenDocker())
        assert helpers.cleanup_collector(_project(tmp_path)) == []
        gnmi, netdev = _printed(out)
        assert gnmi.startswith("Failed to remove the gNMI collector: Could not list gNMI")
        assert netdev.startswith("Failed to remove the netdev reader: Could not inspect")

    def _readers(self, tmp_path):
        me = current_identity()
        other = identity_of(tmp_path / "bob" / ".fabricgym", user="bob")
        mine = FakeContainer(f"fabricgym-netdev-{me.id8}", me.labels(component="netdev-reader"))
        theirs = FakeContainer(
            f"fabricgym-netdev-{other.id8}", other.labels(component="netdev-reader")
        )
        return mine, theirs

    def test_detect_lists_this_installations_netdev_reader(self, tmp_path, monkeypatch):
        mine, theirs = self._readers(tmp_path)
        gnmic, _ = self._containers(tmp_path)
        docker = FakeDocker.of([gnmic, mine, theirs]).install(monkeypatch)
        assert helpers.detect_collector(_project(tmp_path)) == [gnmic.name, mine.name]
        assert docker.removal_calls == []

    def test_cleanup_removes_my_netdev_reader_and_its_scrape_job(self, tmp_path, monkeypatch, out):
        mine, theirs = self._readers(tmp_path)
        project = _project(tmp_path)
        scrape = project / "prometheus" / "scrape.d" / "netdev.yml"
        scrape.parent.mkdir(parents=True)
        scrape.write_text("scrape_configs: []\n")
        docker = FakeDocker.of([mine, theirs], removable={mine.name}).install(monkeypatch)
        assert helpers.cleanup_collector(project) == [mine.name]
        assert docker.removed == [mine.name]
        assert [c.name for c in docker.containers] == [theirs.name]
        assert not scrape.exists()
        assert _printed(out) == [f"Removed netdev reader {mine.name}"]


class TestPortForwards:
    def _manager(self, monkeypatch, **attrs):
        manager = MagicMock(**attrs)
        cls = MagicMock(return_value=manager)
        monkeypatch.setattr("fabricgym._infrastructure.telemetry.PortForwardManager", cls)
        return manager

    def test_detect_returns_the_managers_status(self, monkeypatch):
        statuses = [("tunnel", True, "Running (PID: 7)")]
        self._manager(monkeypatch, **{"status.return_value": statuses})
        assert helpers.detect_port_forwards() == statuses

    def test_detect_failure_is_nothing(self, monkeypatch):
        self._manager(monkeypatch, **{"status.side_effect": ValueError("bad yaml")})
        assert helpers.detect_port_forwards() == []

    def test_cleanup_reports_the_count(self, monkeypatch, out):
        self._manager(monkeypatch, **{"stop_all.return_value": 3})
        assert helpers.cleanup_port_forwards() == 3
        assert _printed(out) == ["Stopped 3 port forward tunnel(s)"]

    def test_cleanup_failure_reports_and_counts_none(self, monkeypatch, out):
        self._manager(monkeypatch, **{"stop_all.side_effect": OSError("read-only fs")})
        assert helpers.cleanup_port_forwards() == 0
        assert _printed(out) == ["Failed to stop port forwards: read-only fs"]
