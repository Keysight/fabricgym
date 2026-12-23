"""`cleanup all --dry-run` prints each action's real plan and removes nothing.

The troubleshooting guide says the dry run "shows every leftover FabricGym
resource". It used to print each action's one-line summary only, so it showed
none (docs/site/contributing/design/installation.md#shared-host). Now each action that can plan prints
what its cleanup would remove and what it would leave alone. The host is a
fake Docker (tests/unit/fake_docker.py) on which any removal fails the test.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from fabricgym._config.installation.api import current
from fabricgym._config.installation.identity import (
    InstallationIdentity,
    current_identity,
    identity_of,
)
from tests.unit.fake_docker import FakeContainer, FakeDocker

runner = CliRunner()


@pytest.fixture
def me(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> InstallationIdentity:
    home = tmp_path / "home" / "me"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FABRICGYM_BOOTSTRAP_DIR", str(current().bootstrap_dir))
    monkeypatch.chdir(tmp_path)
    return current_identity()


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "workspace" / "telemetry"
    path.mkdir(parents=True)
    (path / "docker-compose.yml").write_text("services: {}\n")
    monkeypatch.setattr("fabricgym._cli._teardown_helpers._workspace_telemetry", lambda: path)
    monkeypatch.setattr("fabricgym._cli._teardown_helpers.detect_port_forwards", lambda: [])
    return path.resolve()


@pytest.fixture
def host(me, project, tmp_path) -> FakeDocker:
    other = identity_of(tmp_path / "home" / "bob" / ".fabricgym", user="bob")
    topo = me.bootstrap_dir / "tmp" / "mine.clab.yaml"
    topo.parent.mkdir(parents=True, exist_ok=True)
    topo.write_text("name: p2p\n")
    clab = {"containerlab": "p2p", "clab-topo-file": str(topo), **me.labels()}
    theirs = {
        "containerlab": "bgp-lab",
        "clab-topo-file": str(other.bootstrap_dir / "tmp" / "b.clab.yaml"),
        **other.labels(),
    }
    compose = {
        "com.docker.compose.project": f"fabricgym-{me.id8}",
        "com.docker.compose.service": "prometheus",
        "com.docker.compose.project.working_dir": str(project),
        **me.labels(),
    }
    return FakeDocker.of(
        [
            FakeContainer("clab-p2p-h1", clab),
            FakeContainer("clab-bgp-lab-r1", theirs),
            FakeContainer(f"fabricgym-gnmic-{me.id8}", me.labels(component="gnmi-collector")),
            FakeContainer(f"fabricgym-gnmic-{other.id8}", other.labels(component="gnmi-collector")),
            FakeContainer(f"fabricgym-{me.id8}-prometheus-1", compose),
        ]
    )


def _dry_run(monkeypatch, docker: FakeDocker) -> str:
    from fabricgym._cli.cleanup import cleanup_app

    docker.install(monkeypatch)
    result = runner.invoke(cleanup_app, ["all", "--dry-run"], env={"COLUMNS": "400"})
    assert result.exit_code == 0, result.output
    assert docker.removal_calls == []
    return result.stdout


def test_the_fabric_plan_names_my_labs_and_how_each_is_removed(monkeypatch, host, me):
    out = _dry_run(monkeypatch, host)
    topo = me.bootstrap_dir / "tmp" / "mine.clab.yaml"
    assert "Removes containerlab lab 'p2p'" in out
    assert f"containerlab destroy -t {topo}" in out


def test_the_fabric_plan_lists_another_users_lab_as_left_alone(monkeypatch, host):
    out = _dry_run(monkeypatch, host)
    line = next(ln for ln in out.splitlines() if "bgp-lab" in ln)
    assert "user bob" in line
    assert "left alone" in out


def test_the_telemetry_plan_names_my_collector_and_stack(monkeypatch, host, me):
    out = _dry_run(monkeypatch, host)
    assert f"fabricgym-gnmic-{me.id8}" in out
    assert f"fabricgym-{me.id8}" in out
    assert f"fabricgym-{me.id8}-prometheus-1" in out


def test_the_telemetry_plan_never_names_another_users_collector(monkeypatch, host, tmp_path):
    other = identity_of(tmp_path / "home" / "bob" / ".fabricgym", user="bob")
    out = _dry_run(monkeypatch, host)
    assert f"fabricgym-gnmic-{other.id8}" not in out


def test_an_empty_host_says_there_is_nothing(monkeypatch, me, project):
    out = _dry_run(monkeypatch, FakeDocker.of([]))
    assert "No containerlab labs this installation deployed" in out
    assert "No gNMI collector" in out


def test_the_dry_run_never_calls_a_handler(monkeypatch, me, project):
    from fabricgym._cli._cleanup_registry import CleanupAction
    from fabricgym._cli.cleanup import cleanup_app

    called: list[str] = []
    actions = [
        CleanupAction(name="x", summary="does x", handler=lambda: called.append("x")),
        CleanupAction(
            name="y",
            summary="does y",
            handler=lambda: called.append("y"),
            plan=lambda: ["would remove thing-1"],
        ),
    ]
    monkeypatch.setattr("fabricgym._cli.cleanup.all_cleanup_actions", lambda: actions)
    result = runner.invoke(cleanup_app, ["all", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert called == []
    assert "does x" in result.stdout
    assert "would remove thing-1" in result.stdout
