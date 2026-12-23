"""`verify-owner`: destroying a recorded lab first checks its live containers are ours.

The lab name is the bound fabric's name, and `containerlab destroy -t` selects
containers by that name, so an old deployed file could destroy a same-named lab
someone else deployed later. Every destroy of a containerlab deployment
(`cleanup fabric -t`, `run --destroy`, the demo) goes through `plan_destroy`,
so the step guards all of them.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from fabricgym._config.installation.identity import (
    InstallationIdentity,
    current_identity,
    identity_of,
)
from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState
from fabricgym._infrastructure.fabric.containerlab_deployer import NewContainerlabDeployer
from fabricgym._infrastructure.fabric.lab_ownership import ForeignLabError
from tests.unit.fake_docker import FakeContainer, FakeDocker
from tests.unit.infrastructure.fabric.helpers import clab_platform

runner = CliRunner()


@pytest.fixture
def me(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> InstallationIdentity:
    from fabricgym._config.installation.api import current

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("FABRICGYM_BOOTSTRAP_DIR", str(current().bootstrap_dir))
    return current_identity()


@pytest.fixture
def other(tmp_path: Path) -> InstallationIdentity:
    return identity_of(tmp_path / "other" / ".fabricgym", user="other")


def _topo(ident: InstallationIdentity) -> Path:
    path = ident.bootstrap_dir / "tmp" / "lab1.clab.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("name: lab1\n")
    return path


def _deployed(tmp_path: Path, topo: Path) -> tuple[DeployedTopology, Path]:
    deployed = DeployedTopology(
        name="lab1",
        state=DeploymentState.DEPLOYED,
        platform="containerlab",
        nodes=[],
        links=[],
        platform_stash={"containerlab": {"lab_name": "lab1", "topo_file": str(topo)}},
    )
    path = tmp_path / "lab1.yaml"
    deployed.save_yaml(path)
    return deployed, path


def _lab(topo: Path | str, labels: dict[str, str]) -> list[FakeContainer]:
    return [
        FakeContainer(
            name=f"clab-lab1-{n}",
            labels={"containerlab": "lab1", "clab-topo-file": str(topo), **labels},
        )
        for n in ("h1", "h2")
    ]


def test_the_plan_checks_the_owner_before_removing_the_lab(me, tmp_path) -> None:
    deployed, _ = _deployed(tmp_path, _topo(me))
    steps = NewContainerlabDeployer(mapping=clab_platform()).plan_destroy(deployed, None)
    assert [s.action for s in steps] == ["verify-owner", "remove-lab"]
    assert "lab1" in steps[0].summary and "refuses" in steps[0].summary


def test_another_installations_live_lab_is_refused_and_the_file_kept(
    me, other, tmp_path, monkeypatch
) -> None:
    deployed, path = _deployed(tmp_path, _topo(me))
    theirs = other.bootstrap_dir / "tmp" / "lab1.clab.yaml"
    fake = FakeDocker.of(_lab(theirs, other.labels())).install(monkeypatch)
    with pytest.raises(ForeignLabError) as refused:
        NewContainerlabDeployer(mapping=clab_platform()).destroy(deployed, topology_path=path)
    assert "user other" in str(refused.value)
    assert str(other.bootstrap_dir) not in str(refused.value)
    assert fake.removal_calls == []
    assert DeployedTopology.load_yaml(path).state == DeploymentState.DEPLOYED


def test_force_does_not_override_the_owner_check(me, other, tmp_path, monkeypatch) -> None:
    deployed, path = _deployed(tmp_path, _topo(me))
    fake = FakeDocker.of(_lab("/elsewhere/lab1.clab.yaml", other.labels())).install(monkeypatch)
    with pytest.raises(ForeignLabError):
        NewContainerlabDeployer(mapping=clab_platform()).destroy(
            deployed, topology_path=path, force=True
        )
    assert fake.removal_calls == []


def test_a_plain_containerlab_lab_of_the_same_name_is_refused(me, tmp_path, monkeypatch) -> None:
    deployed, path = _deployed(tmp_path, _topo(me))
    fake = FakeDocker.of(_lab(tmp_path / "labs" / "lab1.clab.yaml", {})).install(monkeypatch)
    with pytest.raises(ForeignLabError, match="not deployed by FabricGym"):
        NewContainerlabDeployer(mapping=clab_platform()).destroy(deployed, topology_path=path)
    assert fake.removal_calls == []


@pytest.mark.parametrize("legacy", [False, True], ids=["labelled", "legacy"])
def test_my_live_lab_is_destroyed(me, tmp_path, monkeypatch, legacy) -> None:
    topo = _topo(me)
    deployed, path = _deployed(tmp_path, topo)
    lab = _lab(topo, {} if legacy else me.labels())
    fake = FakeDocker.of(lab, removable={c.name for c in lab}).install(monkeypatch)
    NewContainerlabDeployer(mapping=clab_platform()).destroy(deployed, topology_path=path)
    assert fake.destroyed_topo_files == [str(topo)]
    assert DeployedTopology.load_yaml(path).state == DeploymentState.DESTROYED


def test_a_lab_already_gone_still_runs_the_plan_and_marks_the_file(
    me, tmp_path, monkeypatch
) -> None:
    topo = _topo(me)
    deployed, path = _deployed(tmp_path, topo)
    fake = FakeDocker.of([]).install(monkeypatch)
    NewContainerlabDeployer(mapping=clab_platform()).destroy(deployed, topology_path=path)
    assert fake.destroyed_topo_files == [str(topo)]
    assert DeployedTopology.load_yaml(path).state == DeploymentState.DESTROYED


def test_cleanup_t_refuses_a_foreign_lab_and_exits_1(me, other, tmp_path, monkeypatch) -> None:
    from fabricgym._cli.fabric import fabric_app
    from tests.fabric_paths_helpers import library_only

    library_only(monkeypatch)
    _, path = _deployed(tmp_path, _topo(me))
    fake = FakeDocker.of(_lab("/elsewhere/lab1.clab.yaml", other.labels())).install(monkeypatch)
    result = runner.invoke(fabric_app, ["cleanup", "-t", str(path), "--yes", "--force"])
    assert result.exit_code == 1, result.output
    assert "user other" in result.output
    assert str(other.bootstrap_dir) not in result.output
    assert fake.removal_calls == []
    assert DeployedTopology.load_yaml(path).state == DeploymentState.DEPLOYED
