"""`cleanup fabric` without `-t`: only this installation's labs, never anyone else's.

The host is a fake Docker (tests/unit/fake_docker.py) holding every container
kind of the shared-host proposal's table. A removal of anything the test did
not allow fails it, so "--yes never reaches a foreign lab" is checked by the
fake itself as well as by the assertions.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from fabricgym._config.installation.api import current
from fabricgym._config.installation.identity import (
    InstallationIdentity,
    current_identity,
    identity_of,
)
from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState
from tests.unit.fake_docker import FakeContainer, FakeDocker

runner = CliRunner()

MINE = {"clab-p2p-linux-h1", "clab-p2p-linux-leaf-1", "clab-leaf-spine-s1"}


@pytest.fixture
def me(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> InstallationIdentity:
    """This test's own installation (a tmp bootstrap dir) and a tmp HOME."""
    home = tmp_path / "home" / "me"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    bootstrap = current().bootstrap_dir
    monkeypatch.setenv("FABRICGYM_BOOTSTRAP_DIR", str(bootstrap))
    (bootstrap / "tmp").mkdir(exist_ok=True)
    return current_identity()


def _node(lab: str, name: str, topo: Path | str, labels: dict[str, str]) -> FakeContainer:
    return FakeContainer(
        name=f"clab-{lab}-{name}",
        labels={"containerlab": lab, "clab-topo-file": str(topo), **labels},
    )


def _topo(ident: InstallationIdentity, stem: str) -> Path:
    path = ident.bootstrap_dir / "tmp" / f"{stem}.clab.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("name: x\n")
    return path


@pytest.fixture
def other(tmp_path: Path) -> InstallationIdentity:
    return identity_of(tmp_path / "home" / "other" / ".fabricgym", user="other")


@pytest.fixture
def host(me, other, tmp_path) -> list[FakeContainer]:
    other_topo = other.bootstrap_dir / "tmp" / "c.clab.yaml"
    return [
        _node("p2p-linux", "h1", _topo(me, "a"), me.labels()),
        _node("p2p-linux", "leaf-1", _topo(me, "a"), me.labels()),
        _node("leaf-spine", "s1", _topo(me, "b"), {}),
        _node("bgp-lab", "r1", other_topo, other.labels()),
        _node("old-lab", "x1", tmp_path / "srv" / ".fabricgym" / "tmp" / "o.clab.yaml", {}),
        _node("my-own-lab", "n1", tmp_path / "labs" / "mine.clab.yaml", {}),
        _node("mixed", "a", _topo(me, "d"), me.labels()),
        _node("mixed", "b", _topo(me, "d"), other.labels()),
        FakeContainer(name="postgres", labels={"com.example": "db"}),
    ]


def _deployed(path: Path, topo: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    DeployedTopology(
        name="p2p-linux",
        state=DeploymentState.DEPLOYED,
        platform="containerlab",
        nodes=[],
        links=[],
        platform_stash={"containerlab": {"lab_name": "p2p-linux", "topo_file": str(topo)}},
    ).save_yaml(path)
    return path


def _invoke(args: list[str], input: str | None = None):
    from fabricgym._cli.fabric import fabric_app

    return runner.invoke(fabric_app, ["cleanup", *args], input=input)


def test_yes_destroys_exactly_my_labs_by_their_topology_files(me, host, monkeypatch) -> None:
    fake = FakeDocker.of(host, removable=MINE).install(monkeypatch)
    result = _invoke(["--yes"])
    assert result.exit_code == 0, result.output
    assert sorted(fake.destroyed_topo_files) == sorted([str(_topo(me, "a")), str(_topo(me, "b"))])
    assert set(fake.removed) == MINE


def test_matching_deployed_files_are_marked_destroyed_by_cleanup(me, host, monkeypatch) -> None:
    FakeDocker.of(host, removable=MINE).install(monkeypatch)
    in_library = _deployed(current().workspace / "fabric" / "deployed" / "p2p.yaml", _topo(me, "a"))
    last = _deployed(me.bootstrap_dir / "last-deployed.yaml", _topo(me, "a"))
    assert _invoke(["--yes"]).exit_code == 0
    for path in (in_library, last):
        reloaded = DeployedTopology.load_yaml(path)
        assert reloaded.state == DeploymentState.DESTROYED
        assert reloaded.destroyed_by == "cleanup_command"


def test_output_names_other_labs_by_name_and_user_only(me, other, host, monkeypatch) -> None:
    FakeDocker.of(host, removable=MINE).install(monkeypatch)
    result = _invoke(["--yes"])
    out = result.output
    assert "Containerlab labs this installation deployed" in out
    assert "Not this installation's, left alone" in out
    for lab in ("bgp-lab", "old-lab", "my-own-lab", "mixed"):
        assert lab in out
    assert "user other" in out
    assert str(other.bootstrap_dir) not in out


def test_a_probable_fabricgym_lab_of_mine_prints_its_destroy_command(
    me, tmp_path, monkeypatch
) -> None:
    topo = tmp_path / "home" / "me" / "moved" / ".fabricgym" / "tmp" / "z.clab.yaml"
    fake = FakeDocker.of([_node("orphan", "n", topo, {})]).install(monkeypatch)
    result = _invoke(["--yes"])
    assert result.exit_code == 0, result.output
    assert f"containerlab destroy -t {topo}" in result.output
    assert fake.removal_calls == []


def test_nothing_ours_exits_0_and_removes_nothing(me, other, tmp_path, monkeypatch) -> None:
    fake = FakeDocker.of(
        [_node("bgp-lab", "r1", other.bootstrap_dir / "tmp" / "c.clab.yaml", other.labels())]
    ).install(monkeypatch)
    result = _invoke(["--yes"])
    assert result.exit_code == 0, result.output
    assert "No containerlab labs this installation deployed" in result.output
    assert fake.removal_calls == []


def test_declining_the_prompt_removes_nothing(me, host, monkeypatch) -> None:
    fake = FakeDocker.of(host).install(monkeypatch)
    result = _invoke([], input="n\n")
    assert result.exit_code == 0, result.output
    assert "Destroy the 2 labs this installation deployed?" in result.output
    assert fake.removal_calls == []


def test_a_failed_owned_destroy_exits_1_and_still_removes_the_rest(me, host, monkeypatch) -> None:
    fake = FakeDocker.of(host, removable=MINE).install(monkeypatch)
    fake.failing_topo_files.add(str(_topo(me, "a")))
    result = _invoke(["--yes"])
    assert result.exit_code == 1, result.output
    assert "clab-leaf-spine-s1" in fake.removed
    assert "destroy blew up" in result.output


def test_a_gone_topology_file_falls_back_to_removing_the_owned_containers(me, monkeypatch) -> None:
    gone = me.bootstrap_dir / "tmp" / "gone.clab.yaml"
    fake = FakeDocker.of(
        [_node("lost", "a", gone, me.labels())], removable={"clab-lost-a"}
    ).install(monkeypatch)
    result = _invoke(["--yes"])
    assert result.exit_code == 0, result.output
    assert fake.removal_calls == [["docker", "rm", "-f", "clab-lost-a"]]
    assert "docker rm -f" in result.output


def test_a_failing_docker_exits_1(me, monkeypatch) -> None:
    import subprocess

    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", "daemon down")
    )
    result = _invoke(["--yes"])
    assert result.exit_code == 1
    assert "daemon down" in result.output


class TestPlanWithoutTopology:
    def test_plan_is_json_on_stdout_and_removes_nothing(self, me, host, monkeypatch) -> None:
        fake = FakeDocker.of(host).install(monkeypatch)
        result = _invoke(["--plan"])
        assert result.exit_code == 0, result.output
        payload = json.loads(result.stdout)
        assert payload["scope"] == "installation"
        assert {lab["lab"] for lab in payload["labs"]} == {"p2p-linux", "leaf-spine"}
        assert {f["lab"] for f in payload["not_ours"]} == {
            "bgp-lab",
            "old-lab",
            "my-own-lab",
            "mixed",
        }
        assert fake.removal_calls == []

    def test_plan_names_no_other_installations_path(self, me, other, host, monkeypatch) -> None:
        FakeDocker.of(host).install(monkeypatch)
        result = _invoke(["--plan"])
        assert str(other.bootstrap_dir) not in result.stdout

    def test_executing_runs_exactly_the_planned_steps(self, me, host, monkeypatch) -> None:
        deployed = _deployed(
            current().workspace / "fabric" / "deployed" / "p2p.yaml", _topo(me, "a")
        )
        FakeDocker.of(host).install(monkeypatch)
        planned = json.loads(_invoke(["--plan"]).stdout)

        fake = FakeDocker.of(host, removable=MINE).install(monkeypatch)
        executed: list[dict] = []
        from fabricgym._infrastructure.fabric import lab_ownership

        real = lab_ownership._execute_step

        def record(step, arg, **kw):
            executed.append(step.to_json())
            return real(step, arg, **kw)

        with patch.object(lab_ownership, "_execute_step", record):
            assert _invoke(["--yes"]).exit_code == 0
        assert executed == [s for lab in planned["labs"] for s in lab["steps"]]
        assert any(s["action"] == "mark-destroyed" for s in executed)
        assert fake.destroyed_topo_files
        assert DeployedTopology.load_yaml(deployed).state == DeploymentState.DESTROYED


def test_cleanup_all_yes_never_reaches_a_foreign_lab(me, host, monkeypatch) -> None:
    from fabricgym._cli.cleanup import cleanup_app

    fake = FakeDocker.of(host, removable=MINE).install(monkeypatch)
    with (
        patch("fabricgym._cli._teardown_helpers.detect_telemetry", return_value=[]),
        patch("fabricgym._cli._teardown_helpers.detect_port_forwards", return_value=[]),
    ):
        result = runner.invoke(cleanup_app, ["all", "--yes"])
    assert result.exit_code == 0, result.output
    assert set(fake.removed) == MINE
    for call in fake.removal_calls:
        assert not any(lab in " ".join(call) for lab in ("bgp-lab", "old-lab", "my-own", "mixed"))
