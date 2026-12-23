"""`fabricgym run` hands the run the lab file it ran on: the bound or the deployed file.

`lab status` matches a pipeline's smoke run by this record, so it must name the
file `run -t` resolved to, not the topology's name.
"""

from __future__ import annotations

import os
from contextlib import ExitStack
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from rich.console import Console

from fabricgym._cli.run_execution import execute_workload
from tests.unit.cli.helpers import common_run_args
from tests.unit.cli.test_run_destroy import _PLATFORM, deployer  # noqa: F401  (fixture)

pytestmark = pytest.mark.usefixtures("cwd_workspace", "workload_pushes_otlp")


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "fabric" / "platforms").mkdir(parents=True)
    (tmp_path / "fabric" / "platforms" / "containerlab.yaml").write_text(_PLATFORM)
    (tmp_path / "fabric" / "bound").mkdir()
    bound = tmp_path / "fabric" / "bound" / "t.yaml"
    bound.write_text(
        "file_kind: bound_topology\nname: t\ntemplate: flat\nparams:\n  hosts: 0\n"
        "platform: containerlab\nnodes: []\nlinks: []\n"
    )
    return tmp_path


def _source(topology) -> Any:
    with ExitStack() as stack:
        stack.enter_context(patch("fabricgym._infrastructure.workloads.traffic.TrafficRunner"))
        stack.enter_context(
            patch("fabricgym._validation.topology_lint.TopologyLinter.fix_modeline")
        )
        orch = stack.enter_context(patch("fabricgym._application.orchestrator.RunOrchestrator"))
        orch.return_value.execute.return_value = MagicMock(
            run_id="r1",
            metrics=MagicMock(jct_seconds=0.0, throughput_gbps=None, sweep_results=None),
            artifacts={},
            run_name="e1",
        )
        execute_workload(**common_run_args(topology, console=Console(record=True)))
    return orch.return_value.execute.call_args.args[0].topology_source


def test_a_run_on_a_bound_file_records_the_bound_file(workspace, deployer):  # noqa: F811
    deployer.deploy.return_value.deployed_at = "2026-11-24T00:00:00+00:00"
    source = _source(workspace / "fabric" / "bound" / "t.yaml")
    assert source == {
        "lab_dir": os.path.abspath(workspace),
        "path": "bound/t.yaml",
        "deployed_at": "2026-11-24T00:00:00+00:00",
    }


def test_a_run_on_a_deployed_file_records_the_deployed_file(workspace, deployer):  # noqa: F811
    deployed = deployer.deploy.return_value.model_copy(
        update={"deployed_at": "2026-11-24T00:00:00+00:00"}
    )
    path = workspace / "fabric" / "deployed" / "t.yaml"
    path.parent.mkdir()
    deployed.save_yaml(path)
    source = _source(path)
    assert source == {
        "lab_dir": os.path.abspath(workspace),
        "path": "deployed/t.yaml",
        "deployed_at": "2026-11-24T00:00:00+00:00",
    }
    deployer.deploy.assert_not_called()
