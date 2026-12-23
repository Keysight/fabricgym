"""`fabricgym run --destroy` tears down the topology it deployed however the run ends."""

from __future__ import annotations

from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import pytest
import typer
from rich.console import Console

from fabricgym._cli.run_execution import execute_workload, last_deployed_path
from fabricgym._domain.fabric.deployed import (
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole
from tests.unit.cli.helpers import common_run_args

pytestmark = pytest.mark.usefixtures("cwd_workspace", "workload_pushes_otlp")

_PLATFORM = (
    "file_kind: platform\nname: containerlab\n"
    "addressing:\n  source: allocate\n  fabric_base: '10.0.0.0/24'\n"
    "  host_base: '10.0.0.0/24'\n"
    "  fabric_prefix: 24\n  host_prefix: 24\n"
    "role_defaults: {spine: {nos: linux}, leaf: {nos: linux}, host: {nos: linux}}\n"
    "kind_mappings:\n  linux:\n    config_method: exec\n    telemetry: none\n"
)


@pytest.fixture
def bound(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "fabric" / "platforms").mkdir(parents=True)
    (tmp_path / "fabric" / "platforms" / "containerlab.yaml").write_text(_PLATFORM)
    path = tmp_path / "bound.yaml"
    path.write_text(
        "file_kind: bound_topology\nname: t\ntemplate: flat\nparams:\n  hosts: 0\n"
        "platform: containerlab\nnodes: []\nlinks: []\n"
    )
    return path


@pytest.fixture
def deployer(monkeypatch):
    fake = MagicMock()
    hosts = [
        DeployedNode(
            name=f"host{i}",
            role=NodeRole.HOST,
            tier=0,
            profile="adhoc",
            kind="linux",
            nos_version="unknown",
            control_address=f"192.0.2.{i}",
            interfaces=[],
            executor=ExecutorConfig(type="ssh", host=f"192.0.2.{i}", interface="eth1"),  # type: ignore[call-arg]
            telemetry=[],
        )
        for i in (1, 2)
    ]
    fake.deploy.return_value = DeployedTopology(
        name="t", state=DeploymentState.DEPLOYED, platform="containerlab", nodes=hosts, links=[]
    )
    monkeypatch.setattr("fabricgym._cli.run_execution._load_deployer", lambda *a, **kw: fake)
    monkeypatch.setattr("fabricgym._cli.run_execution.measure_bandwidth", lambda *a, **kw: None)
    return fake


def _run(bound, *, outcome=None, destroy=True) -> tuple[int, str]:
    """Run with the orchestrator returning a result, or raising ``outcome``.

    Returns the exit code (0 when the run returns normally) and the console text.
    """
    console = Console(record=True, width=300)
    with ExitStack() as stack:
        stack.enter_context(patch("fabricgym._infrastructure.workloads.traffic.TrafficRunner"))
        stack.enter_context(
            patch("fabricgym._validation.topology_lint.TopologyLinter.fix_modeline")
        )
        orch = stack.enter_context(patch("fabricgym._application.orchestrator.RunOrchestrator"))
        if outcome is None:
            orch.return_value.execute.return_value = MagicMock(
                run_id="r1",
                metrics=MagicMock(jct_seconds=0.0, throughput_gbps=None, sweep_results=None),
                artifacts={},
                run_name="e1",
            )
        else:
            orch.return_value.execute.side_effect = outcome
        try:
            execute_workload(**common_run_args(bound, destroy=destroy, console=console))
        except typer.Exit as e:
            return e.exit_code, console.export_text()
    return 0, console.export_text()


def test_a_successful_run_is_torn_down(bound, deployer):
    code, _ = _run(bound)
    assert code == 0
    deployer.destroy.assert_called_once()


def test_a_run_that_raises_is_torn_down_and_still_fails(bound, deployer):
    code, text = _run(bound, outcome=RuntimeError("workload exploded"))
    assert code == 1
    assert "workload exploded" in text
    deployer.destroy.assert_called_once()


def test_a_run_that_exits_is_torn_down_with_its_exit_code(bound, deployer):
    code, _ = _run(bound, outcome=typer.Exit(code=3))
    assert code == 3
    deployer.destroy.assert_called_once()


def test_an_interrupted_run_is_torn_down(bound, deployer):
    with pytest.raises(KeyboardInterrupt):
        _run(bound, outcome=KeyboardInterrupt())
    deployer.destroy.assert_called_once()


def test_without_destroy_nothing_is_torn_down(bound, deployer):
    code, _ = _run(bound, outcome=RuntimeError("workload exploded"), destroy=False)
    assert code == 1
    deployer.destroy.assert_not_called()


def _names_the_cleanup(text: str) -> None:
    deployed_file = str(last_deployed_path())
    assert "clab refused" in text
    assert f"fabricgym cleanup fabric -t {deployed_file}" in text


def test_a_failed_teardown_after_a_failed_run_keeps_the_runs_exit_code(bound, deployer):
    deployer.destroy.side_effect = RuntimeError("clab refused")
    code, text = _run(bound, outcome=typer.Exit(code=3))
    assert code == 3
    _names_the_cleanup(text)


def test_a_failed_teardown_after_a_failed_run_keeps_the_runs_error(bound, deployer):
    deployer.destroy.side_effect = RuntimeError("clab refused")
    code, text = _run(bound, outcome=RuntimeError("workload exploded"))
    assert code == 1
    assert "workload exploded" in text
    _names_the_cleanup(text)


def test_a_failed_teardown_after_a_successful_run_exits_non_zero(bound, deployer):
    deployer.destroy.side_effect = RuntimeError("clab refused")
    code, text = _run(bound)
    assert code == 1
    _names_the_cleanup(text)
