"""A deploy that fails partway says how to recover, in the deployer's own words."""

from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import typer
from rich.console import Console
from typer.testing import CliRunner

from fabricgym._cli.fabric import fabric_app
from fabricgym._cli.run_execution import execute_workload
from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState
from fabricgym._infrastructure.fabric.deployers import DEPLOYERS
from tests.fabric_paths_helpers import library_only
from tests.unit.cli.helpers import common_run_args

CLAB_HINT = "`fabricgym cleanup fabric` removes this installation's labs"
DEVICE_HINT = "Devices configured before the failure keep their new configuration"


def test_every_deployer_declares_a_recovery_hint():
    assert DEPLOYERS["containerlab"].deploy_failure_hint.endswith(f"{CLAB_HINT}.")
    for name in ("physical", "nic-host"):
        assert DEPLOYERS[name].deploy_failure_hint.startswith(DEVICE_HINT), name


# --- fabric deploy -----------------------------------------------------------


@pytest.fixture
def library(monkeypatch):
    library_only(monkeypatch)


def _deploy(tmp_path: Path, platform: str, error: BaseException):
    bound = BoundTopology(
        name="test", template="clos", params={}, platform=platform, nodes=[], links=[]
    )
    bound_path = tmp_path / "bound.yaml"
    bound.save_yaml(bound_path)
    deployer = MagicMock()
    deployer.deploy.side_effect = error
    with patch("fabricgym._cli.fabric._load_deployer", return_value=deployer):
        return CliRunner().invoke(
            fabric_app,
            ["deploy", "--topology", str(bound_path), "--output", str(tmp_path / "d.yaml")],
        )


def test_fabric_deploy_containerlab_failure_names_the_cleanup(tmp_path, library):
    error = RuntimeError("containerlab deploy failed: boom")
    result = _deploy(tmp_path, "containerlab", error)
    assert result.exit_code == 1
    assert result.exception is error  # the error itself still surfaces
    assert CLAB_HINT in result.output


def test_fabric_deploy_physical_partial_failure_says_devices_keep_config(tmp_path, library):
    from fabricgym._infrastructure.fabric.physical_deployer import DeployPartialFailure

    partial = DeployedTopology(
        name="test", state=DeploymentState.FAILED, platform="physical", nodes=[], links=[]
    )
    error = DeployPartialFailure(RuntimeError("verify failed on leaf2"), partial_topology=partial)
    result = _deploy(tmp_path, "physical", error)
    assert result.exit_code == 1
    assert "Deploy failed partway through" in result.output  # the existing message stays
    assert DEVICE_HINT in result.output


def test_fabric_deploy_physical_unexpected_failure_says_devices_keep_config(tmp_path, library):
    result = _deploy(tmp_path, "physical", RuntimeError("ssh dropped"))
    assert result.exit_code == 1
    assert DEVICE_HINT in result.output


def test_a_halt_before_any_write_gives_no_recovery_hint(tmp_path, library):
    from fabricgym._infrastructure.fabric.drift_checker import DriftError

    result = _deploy(tmp_path, "physical", DriftError("hostname mismatch on leaf1"))
    assert result.exit_code == 1
    assert DEVICE_HINT not in result.output


# --- fabric run --------------------------------------------------------------

_PLATFORM = (
    "file_kind: platform\nname: {name}\ndeployer: {name}\n"
    "addressing:\n  source: allocate\n  fabric_base: '10.0.0.0/24'\n"
    "  host_base: '10.0.0.0/24'\n"
    "  fabric_prefix: 24\n  host_prefix: 24\n"
    "role_defaults: {{spine: {{nos: linux}}, leaf: {{nos: linux}}, host: {{nos: linux}}}}\n"
    "kind_mappings:\n  linux:\n    config_method: exec\n    telemetry: none\n"
)


def _run(
    tmp_path, monkeypatch, platform: str, error: BaseException, *, width: int = 300
) -> tuple[int, str, MagicMock]:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "fabric" / "platforms").mkdir(parents=True)
    (tmp_path / "fabric" / "platforms" / f"{platform}.yaml").write_text(
        _PLATFORM.format(name=platform)
    )
    bound = tmp_path / "bound.yaml"
    bound.write_text(
        "file_kind: bound_topology\nname: t\ntemplate: flat\nparams:\n  hosts: 0\n"
        f"platform: {platform}\nnodes: []\nlinks: []\n"
    )
    deployer = MagicMock()
    deployer.deploy.side_effect = error
    monkeypatch.setattr("fabricgym._cli.run_execution._load_deployer", lambda *a, **kw: deployer)
    console = Console(record=True, width=width)
    with ExitStack() as stack:
        stack.enter_context(
            patch("fabricgym._validation.topology_lint.TopologyLinter.fix_modeline")
        )
        stack.enter_context(patch("fabricgym._cli.fabric._validate_deploy_inputs"))
        try:
            execute_workload(**common_run_args(bound, destroy=True, console=console))
        except typer.Exit as e:
            return e.exit_code, console.export_text(), deployer
    return 0, console.export_text(), deployer


@pytest.mark.usefixtures("cwd_workspace", "workload_pushes_otlp")
def test_run_containerlab_deploy_failure_names_the_cleanup(tmp_path, monkeypatch):
    code, text, deployer = _run(
        tmp_path, monkeypatch, "containerlab", RuntimeError("containerlab deploy failed: boom")
    )
    assert code == 1
    assert "Run failed: containerlab deploy failed: boom" in text
    assert CLAB_HINT in text
    deployer.destroy.assert_not_called()  # --destroy has nothing of its own to tear down


@pytest.mark.usefixtures("cwd_workspace", "workload_pushes_otlp")
def test_run_physical_deploy_failure_says_devices_keep_config(tmp_path, monkeypatch):
    code, text, deployer = _run(tmp_path, monkeypatch, "physical", RuntimeError("ssh dropped"))
    assert code == 1
    assert "Run failed: ssh dropped" in text
    assert DEVICE_HINT in text
    deployer.destroy.assert_not_called()


@pytest.mark.usefixtures("cwd_workspace", "workload_pushes_otlp")
def test_run_halt_keeps_long_commands_on_one_line(tmp_path, monkeypatch):
    """A halt's recovery command is printed unbroken on a narrow terminal, so
    it can be copied and pasted."""
    from fabricgym._infrastructure.fabric.deploy_halts import DeployValidationHalt

    command = "curl -L -o x.gz 'https://example.invalid/" + "a" * 120 + "'"
    code, text, _ = _run(
        tmp_path,
        monkeypatch,
        "containerlab",
        DeployValidationHalt(f"Load it:\n  {command}"),
        width=60,
    )
    assert code == 1
    assert command in text
    assert CLAB_HINT not in text  # a halt started nothing, so there is nothing to clean up
