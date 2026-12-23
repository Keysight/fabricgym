"""`fabricgym run` calls a workload's ``preflight`` and refuses on it before deploying."""

from __future__ import annotations

import dataclasses
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import typer
from rich.console import Console

from fabricgym._cli.run_execution import execute_workload
from fabricgym._domain.fabric.bound import BoundNode, BoundTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.workloads.registry import default_registry
from fabricgym.workloads import WorkloadError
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


def _run_bound(tmp_path: Path, monkeypatch, preflight) -> tuple[int, str, MagicMock]:  # noqa: ANN001
    """Run against a bound topology with the workload's ``preflight`` replaced.

    The workload also declares ``otlp``, so the telemetry refusal (which runs
    later) cannot be what stops the run.
    """
    real_get = default_registry.get
    monkeypatch.setattr(
        default_registry,
        "get",
        lambda kind: dataclasses.replace(real_get(kind), telemetry=["otlp"], preflight=preflight),
    )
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
        telemetry=[],
    )
    bound_path = tmp_path / "bound.yaml"
    BoundTopology(
        name="t", template="flat", params={}, platform="containerlab", nodes=[node], links=[]
    ).save_yaml(bound_path)
    deployer = MagicMock()
    # Stop at deploy: these tests are only about whether it is reached.
    deployer.deploy.side_effect = RuntimeError("deployed")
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
        except RuntimeError as e:
            assert str(e) == "deployed"
            return 1, console.export_text(), deployer
    return 0, console.export_text(), deployer


def test_a_failing_preflight_refuses_before_deploy(tmp_path, monkeypatch):
    def preflight() -> None:
        raise WorkloadError("needs the [vendor] packages; install them, then run again.")

    code, text, deployer = _run_bound(tmp_path, monkeypatch, preflight)
    assert code == 1
    # Brackets survive: the message is escaped, not read as Rich markup.
    assert "needs the [vendor] packages; install them, then run again." in text
    deployer.deploy.assert_not_called()


def test_a_passing_preflight_lets_the_run_reach_deploy(tmp_path, monkeypatch):
    calls: list[None] = []
    _, _, deployer = _run_bound(tmp_path, monkeypatch, lambda: calls.append(None))
    assert calls == [None]
    deployer.deploy.assert_called_once()


def test_no_preflight_reaches_deploy(tmp_path, monkeypatch):
    _, _, deployer = _run_bound(tmp_path, monkeypatch, None)
    deployer.deploy.assert_called_once()
