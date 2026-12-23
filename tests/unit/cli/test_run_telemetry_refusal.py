"""`fabricgym run` refuses a run whose telemetry cannot be recorded before it deploys."""

from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import typer
from rich.console import Console

from fabricgym._cli.run_execution import execute_workload
from fabricgym._domain.fabric.bound import BoundNode, BoundTopology
from fabricgym._domain.fabric.graph import NodeRole
from tests.unit.cli.helpers import common_run_args

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("cwd_workspace")]

_PLATFORM = (
    "file_kind: platform\nname: containerlab\ndeployer: containerlab\n"
    "addressing:\n  source: allocate\n  fabric_base: '10.0.0.0/24'\n"
    "  host_base: '10.0.0.0/24'\n"
    "  fabric_prefix: 24\n  host_prefix: 24\n"
    "role_defaults: {spine: {nos: linux}, leaf: {nos: linux}, host: {nos: linux}}\n"
    "kind_mappings:\n  linux:\n    config_method: exec\n    telemetry: none\n"
)


def _run_bound(
    tmp_path: Path, monkeypatch, telemetry: list[str] | None
) -> tuple[int, str, MagicMock]:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "fabric" / "platforms").mkdir(parents=True)
    (tmp_path / "fabric" / "platforms" / "containerlab.yaml").write_text(_PLATFORM)
    node = BoundNode(
        name="leaf1",
        role=NodeRole.LEAF,
        tier=1,
        profile="linux-leaf",
        kind="linux",
        nos_version="latest",
        interfaces=[],
        telemetry=telemetry,
    )
    bound_path = tmp_path / "bound.yaml"
    BoundTopology(
        name="t", template="flat", params={}, platform="containerlab", nodes=[node], links=[]
    ).save_yaml(bound_path)
    deployer = MagicMock()
    monkeypatch.setattr("fabricgym._cli.run_execution._load_deployer", lambda *a, **kw: deployer)
    console = Console(record=True, width=300)
    with ExitStack() as stack:
        stack.enter_context(
            patch("fabricgym._validation.topology_lint.TopologyLinter.fix_modeline")
        )
        stack.enter_context(patch("fabricgym._cli.fabric._validate_deploy_inputs"))
        try:
            execute_workload(**common_run_args(bound_path, console=console))
        except typer.Exit as e:
            return e.exit_code, console.export_text(), deployer
    return 0, console.export_text(), deployer


def test_refused_before_deploy_when_nothing_expected(tmp_path, monkeypatch):
    code, text, deployer = _run_bound(tmp_path, monkeypatch, telemetry=[])
    assert code == 1
    assert "Nothing would be recorded" in text
    deployer.deploy.assert_not_called()


def test_refused_before_deploy_when_built_before_declarations(tmp_path, monkeypatch):
    code, text, deployer = _run_bound(tmp_path, monkeypatch, telemetry=None)
    assert code == 1
    assert "rebuild it (`fabric build`)" in text
    deployer.deploy.assert_not_called()
