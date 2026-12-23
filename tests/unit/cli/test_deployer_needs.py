"""What each platform's deployer needs, pinned at every place core asks.

Six places used to ask "is this a physical platform?" by name prefix. They
now ask the deployer the platform file names. These tests pin each place for
the shipped platforms, for a lab-authored ``physical-*`` variant with no
``deployer:`` key (the default rule), and for a lab platform with any name
that names a deployer explicitly.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import typer
from typer.testing import CliRunner

from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState
from tests.fabric_paths_helpers import library_only

_REPO_PLATFORMS = Path(__file__).resolve().parents[3] / "fabric" / "platforms"
runner = CliRunner()

# Platforms whose deployer needs an inventory and credentials, and the rest.
# `rig-b` is a platform file naming `deployer: nic-host`: the case of a
# platform shipped by a plugin under its own name.
_PHYSICAL = ["physical", "physical-l2", "physical-lab", "rack-a"]
_NOT_PHYSICAL = ["containerlab", "nic-host", "rig-b", "sim-a"]


@pytest.fixture(autouse=True)
def _platforms(tmp_path, monkeypatch):
    """A library holding the shipped platform files plus four lab-authored ones.

    ``physical-lab`` has no ``deployer:`` key, so the default rule applies;
    ``rack-a``, ``sim-a`` and ``rig-b`` name their deployer explicitly.
    """
    monkeypatch.chdir(tmp_path)
    library_only(monkeypatch)
    dest = tmp_path / "fabric" / "platforms"
    dest.mkdir(parents=True)
    for p in _REPO_PLATFORMS.glob("*.yaml"):
        shutil.copy(p, dest / p.name)
    physical = (_REPO_PLATFORMS / "physical.yaml").read_text()
    (dest / "physical-lab.yaml").write_text(
        physical.replace("name: physical", "name: physical-lab")
    )
    (dest / "rack-a.yaml").write_text(
        physical.replace("name: physical", "name: rack-a\ndeployer: physical")
    )
    clab = (_REPO_PLATFORMS / "containerlab.yaml").read_text()
    (dest / "sim-a.yaml").write_text(
        clab.replace("name: containerlab", "name: sim-a\ndeployer: containerlab")
    )
    nic_host = (_REPO_PLATFORMS / "nic-host.yaml").read_text()
    (dest / "rig-b.yaml").write_text(nic_host.replace("name: nic-host", "name: rig-b"))


def _read_dirs() -> list[Path]:
    return [Path.cwd() / "fabric"]


def _cred_store(tmp_path: Path) -> Path:
    path = tmp_path / "creds.yaml"
    path.write_text(
        "file_kind: credential_store\ncredentials:\n  lab: {method: ssh_agent, username: admin}\n"
    )
    return path


def _bound(platform: str) -> BoundTopology:
    return BoundTopology(
        name="t", template="clos", params={}, platform=platform, nodes=[], links=[]
    )


def _deployed(platform: str, **kw: Any) -> DeployedTopology:
    fields: dict[str, Any] = {
        "name": "t",
        "state": DeploymentState.DEPLOYED,
        "platform": platform,
        "nodes": [],
        "links": [],
        "platform_stash": {},
    }
    fields.update(kw)
    return DeployedTopology(**fields)


class TestLoadDeployerPicksTheDeployer:
    """Call site: `_load_deployer` (deploy, cleanup, run auto-deploy, demo)."""

    @pytest.mark.parametrize("platform", _PHYSICAL)
    def test_physical_deployer(self, platform, tmp_path):
        from fabricgym._cli.fabric import _load_deployer
        from fabricgym._domain.fabric.credentials import CredentialStore
        from fabricgym._infrastructure.fabric.physical_deployer import PhysicalPlatformDeployer

        store = CredentialStore.load_yaml(_cred_store(tmp_path))
        deployer = _load_deployer(platform, credential_store=store, read_dirs=_read_dirs())
        assert isinstance(deployer, PhysicalPlatformDeployer)

    @pytest.mark.parametrize("platform", _PHYSICAL)
    def test_physical_without_credentials_is_refused(self, platform):
        from fabricgym._cli.fabric import _load_deployer

        with pytest.raises(typer.BadParameter, match="credentials"):
            _load_deployer(platform, read_dirs=_read_dirs())

    @pytest.mark.parametrize("platform", ["containerlab", "sim-a"])
    def test_containerlab_deployer(self, platform):
        from fabricgym._cli.fabric import _load_deployer
        from fabricgym._infrastructure.fabric.containerlab_deployer import (
            NewContainerlabDeployer,
        )

        deployer = _load_deployer(platform, read_dirs=_read_dirs())
        assert isinstance(deployer, NewContainerlabDeployer)

    @pytest.mark.parametrize("platform", ["nic-host", "rig-b"])
    def test_ssh_host_deployer(self, platform):
        from fabricgym._cli.fabric import _load_deployer
        from fabricgym._infrastructure.fabric.nic_host_deployer import NicHostDeployer

        deployer = _load_deployer(platform, ssh_host="user@host", read_dirs=_read_dirs())
        assert isinstance(deployer, NicHostDeployer)
        assert deployer._ssh_host == "user@host"

    @pytest.mark.parametrize("platform", ["nic-host", "rig-b"])
    def test_ssh_host_deployer_without_ssh_host_is_refused(self, platform):
        from fabricgym._cli.fabric import _load_deployer

        with pytest.raises(typer.BadParameter, match="ssh_host"):
            _load_deployer(platform, read_dirs=_read_dirs())


class TestBuildRunsTheInventoryMatcher:
    """Call site: `TopologyBuilder._maybe_run_matcher` (build)."""

    @pytest.mark.parametrize("platform", ["physical", "physical-l2", "physical-lab"])
    def test_physical_requires_an_inventory(self, platform):
        from fabricgym._application.topology_builder import TopologyBuilder

        builder = TopologyBuilder(profiles={}, binding=MagicMock(), platform=platform)
        with pytest.raises(ValueError, match="requires an inventory"):
            builder._maybe_run_matcher(MagicMock())

    @pytest.mark.parametrize("platform", ["containerlab", "nic-host"])
    def test_others_refuse_an_inventory(self, platform):
        from fabricgym._application.topology_builder import TopologyBuilder

        builder = TopologyBuilder(
            profiles={}, binding=MagicMock(), platform=platform, inventory=MagicMock()
        )
        with pytest.raises(ValueError, match="Inventory passed for non-physical"):
            builder._maybe_run_matcher(MagicMock())

    @pytest.mark.parametrize("platform", ["containerlab", "nic-host"])
    def test_others_run_no_matcher(self, platform):
        from fabricgym._application.topology_builder import TopologyBuilder

        builder = TopologyBuilder(profiles={}, binding=MagicMock(), platform=platform)
        assert builder._maybe_run_matcher(MagicMock()) is None


class TestDriftGate:
    """Call site: `fabric drift` refuses platforms without real devices."""

    @pytest.mark.parametrize("platform", _NOT_PHYSICAL)
    def test_refused(self, platform, tmp_path):
        from fabricgym._cli.fabric import fabric_app

        path = tmp_path / "b.yaml"
        _bound(platform).save_yaml(path)
        result = runner.invoke(fabric_app, ["drift", "-t", str(path)], env={"COLUMNS": "300"})
        assert result.exit_code == 1
        assert f"drift requires a physical platform; bound has '{platform}'" in result.output

    @pytest.mark.parametrize("platform", _PHYSICAL)
    def test_passes_the_gate(self, platform, tmp_path):
        from fabricgym._cli.fabric import fabric_app

        path = tmp_path / "b.yaml"
        _bound(platform).save_yaml(path)
        result = runner.invoke(fabric_app, ["drift", "-t", str(path)], env={"COLUMNS": "300"})
        assert "drift requires a physical platform" not in result.output


class TestDeployCredentialFallback:
    """Call site: `fabric deploy` falls back to settings' credentials_file."""

    def _deploy(self, platform, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import fabric_app
        from fabricgym._config.settings import get_settings

        monkeypatch.setattr(
            get_settings(), "credentials_file", str(_cred_store(tmp_path)), raising=False
        )
        path = tmp_path / "b.yaml"
        _bound(platform).save_yaml(path)
        with patch("fabricgym._cli.fabric._load_deployer") as load:
            load.return_value.deploy.return_value = _deployed(platform)
            ssh = ["--ssh-host", "user@host"] if platform in ("nic-host", "rig-b") else []
            result = runner.invoke(
                fabric_app,
                ["deploy", "-t", str(path), "--output", str(tmp_path / "d.yaml"), *ssh],
            )
        assert result.exit_code == 0, result.output
        return load.call_args.kwargs["credential_store"]

    @pytest.mark.parametrize("platform", _PHYSICAL)
    def test_physical_falls_back(self, platform, tmp_path, monkeypatch):
        assert self._deploy(platform, tmp_path, monkeypatch) is not None

    @pytest.mark.parametrize("platform", _NOT_PHYSICAL)
    def test_others_do_not(self, platform, tmp_path, monkeypatch):
        assert self._deploy(platform, tmp_path, monkeypatch) is None


class TestCleanupCredentialFallback:
    """Call site: `_cleanup_credential_store` (cleanup and cleanup --plan)."""

    @pytest.mark.parametrize("platform", _PHYSICAL)
    def test_physical_falls_back(self, platform, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import _cleanup_credential_store, _paths
        from fabricgym._config.settings import get_settings

        monkeypatch.setattr(
            get_settings(), "credentials_file", str(_cred_store(tmp_path)), raising=False
        )
        store = _cleanup_credential_store(_deployed(platform), None, _paths().library)
        assert store is not None

    @pytest.mark.parametrize("platform", _NOT_PHYSICAL)
    def test_others_do_not(self, platform, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import _cleanup_credential_store, _paths
        from fabricgym._config.settings import get_settings

        monkeypatch.setattr(
            get_settings(), "credentials_file", str(_cred_store(tmp_path)), raising=False
        )
        assert _cleanup_credential_store(_deployed(platform), None, _paths().library) is None


class TestCleanupPlanRefusesWithoutCredentials:
    """Call site: `cleanup --plan` refuses up front when credentials are needed."""

    def _plan(self, deployed, tmp_path, monkeypatch):
        import json

        from fabricgym._cli.fabric import fabric_app
        from fabricgym._config.settings import get_settings

        monkeypatch.setattr(get_settings(), "credentials_file", None, raising=False)
        path = tmp_path / "d.yaml"
        deployed.save_yaml(path)
        result = runner.invoke(fabric_app, ["cleanup", "-t", str(path), "--plan"])
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)["steps"]

    @pytest.mark.parametrize("platform", _PHYSICAL)
    def test_physical_refuses(self, platform, tmp_path, monkeypatch):
        [step] = self._plan(_deployed(platform), tmp_path, monkeypatch)
        assert step["action"] == "refuse"
        assert step["summary"].startswith("No credentials:")

    @pytest.mark.parametrize("platform", ["containerlab", "sim-a"])
    def test_containerlab_plans(self, platform, tmp_path, monkeypatch):
        steps = self._plan(_deployed(platform), tmp_path, monkeypatch)
        assert all(s["action"] != "refuse" for s in steps)

    @pytest.mark.parametrize("platform", ["nic-host", "rig-b"])
    def test_ssh_host_platform_plans_from_the_stash(self, platform, tmp_path, monkeypatch):
        deployed = _deployed(platform, platform_stash={platform: {"ssh_host": "user@host"}})
        steps = self._plan(deployed, tmp_path, monkeypatch)
        assert all(s["action"] != "refuse" for s in steps)


class TestRecordedDeployer:
    """A deployed file's `deployer` decides, without the platform file."""

    def test_recorded_deployer_wins_over_a_missing_platform_file(self):
        from fabricgym._cli.fabric import _deployer_needs

        assert _deployer_needs("gone", _read_dirs(), recorded="physical") == {
            "inventory",
            "credentials",
        }
        assert _deployer_needs("gone", _read_dirs()) == frozenset()

    def test_cleanup_builds_the_recorded_deployer_without_the_platform_file(self, tmp_path):
        from fabricgym._cli.fabric import fabric_app

        path = tmp_path / "d.yaml"
        _deployed(
            "gone", deployer="nic-host", platform_stash={"gone": {"ssh_host": "u@h"}}
        ).save_yaml(path)
        with patch("fabricgym._cli.fabric._load_deployer") as load:
            result = runner.invoke(fabric_app, ["cleanup", "-t", str(path)])
        assert result.exit_code == 0, result.output
        assert load.call_args.kwargs["deployer"] == "nic-host"
        assert load.call_args.kwargs["ssh_host"] == "u@h"

    def test_unknown_recorded_deployer_refuses_cleanup_plan(self, tmp_path, monkeypatch):
        steps = TestCleanupPlanRefusesWithoutCredentials()._plan(
            _deployed("gone", deployer="no-such-deployer"), tmp_path, monkeypatch
        )
        [step] = steps
        assert step["action"] == "refuse"
        assert "names deployer 'no-such-deployer'" in step["summary"]
        assert "Install the plugin that provides it" in step["summary"]


def test_every_shipped_platform_names_a_registered_deployer():
    from fabricgym._infrastructure.fabric.deployers import DEPLOYERS
    from tests.platform_helpers import shipped_platform

    for path in _REPO_PLATFORMS.glob("*.yaml"):
        mapping = shipped_platform(path.stem)
        assert mapping.deployer is not None, f"{path.name} should name its deployer"
        assert mapping.deployer in DEPLOYERS


class TestPlatformNamedForItsRig:
    """A deployed file written before `deployer:` existed, for a platform whose
    file names `deployer: nic-host`, plans the same teardown as before."""

    def _old_deployed(self) -> DeployedTopology:
        from fabricgym._domain.fabric.deployed import (
            DeployedInterface,
            DeployedNode,
            ExecutorConfig,
        )
        from fabricgym._domain.fabric.graph import NodeRole

        node = DeployedNode(
            name="host1",
            role=NodeRole.HOST,
            tier=0,
            profile="netshoot-host",
            kind="linux",
            nos_version="latest",
            fabric_ip="10.0.0.1",
            control_address="",
            interfaces=[
                DeployedInterface(
                    name="eth1", ip="10.0.0.1", prefix_len=24, peer="host2", peer_port="eth1"
                )
            ],
            executor=ExecutorConfig.model_validate(
                {"type": "ssh", "host": "user@rig", "interface": "eth1"}
            ),
        )
        return _deployed("rig-a", nodes=[node], platform_stash={"rig-a": {"ssh_host": "user@rig"}})

    def test_old_deployed_file_plans_through_the_platform_file(self, tmp_path, monkeypatch):
        nic_host = (_REPO_PLATFORMS / "nic-host.yaml").read_text()
        (Path.cwd() / "fabric" / "platforms" / "rig-a.yaml").write_text(
            nic_host.replace("name: nic-host", "name: rig-a")
        )
        deployed = self._old_deployed()
        assert deployed.deployer is None
        steps = TestCleanupPlanRefusesWithoutCredentials()._plan(deployed, tmp_path, monkeypatch)
        assert steps == [
            {
                "node": "host1",
                "action": "flush-interface",
                "summary": (
                    "Flushes every address on eth1 of host1 over SSH to user@rig; "
                    "a failure warns and cleanup continues."
                ),
                "commands": ["sudo ip addr flush dev eth1"],
            }
        ]

    def test_without_the_platform_file_cleanup_names_the_fix(self, tmp_path, monkeypatch):
        [step] = TestCleanupPlanRefusesWithoutCredentials()._plan(
            self._old_deployed(), tmp_path, monkeypatch
        )
        assert step["action"] == "refuse"
        assert "'rig-a' names no deployer" in step["summary"]
        assert "install the plugin that provides the platform" in step["summary"]
