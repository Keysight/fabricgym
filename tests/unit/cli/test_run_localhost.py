"""`fabricgym run --topology localhost` uses the built-in topology."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import typer

import fabricgym._domain.workloads.runtime as runtime_mod
import fabricgym._infrastructure.telemetry.otel as otel_pkg
from fabricgym._cli.run import resolve_run_topology
from fabricgym._cli.run_execution import execute_workload
from fabricgym._domain.fabric.deployed import DeployedTopology
from tests.unit.cli.helpers import common_run_args

pytestmark = pytest.mark.unit


def test_resolves_to_the_builtin_from_any_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    t = resolve_run_topology("localhost")
    assert isinstance(t, DeployedTopology) and t.name == "localhost"


def test_impairments_on_localhost_are_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    imp = tmp_path / "imp.yaml"
    imp.write_text("impairments: []\n")
    with pytest.raises(typer.Exit):
        execute_workload(**common_run_args(resolve_run_topology("localhost"), impairments_file=imp))
    assert "impairments need a topology in a lab" in capsys.readouterr().out


def test_a_localhost_run_of_a_workload_declaring_no_telemetry_is_refused(
    tmp_path, monkeypatch, capsys
):
    """localhost declares `telemetry: none` (no host exception), so only a
    workload that pushes its own telemetry gives the run anything to record."""
    monkeypatch.chdir(tmp_path)
    with pytest.raises(typer.Exit):
        execute_workload(**common_run_args(resolve_run_topology("localhost")))
    assert "Nothing would be recorded" in capsys.readouterr().out


@pytest.mark.usefixtures("workload_pushes_otlp")
def test_a_run_on_localhost_reaches_the_workload(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path / "results"))
    monkeypatch.setattr(otel_pkg, "OtelCollection", MagicMock())
    seen: list = []
    real = runtime_mod.RuntimeContext
    monkeypatch.setattr(
        runtime_mod, "RuntimeContext", lambda **kw: seen.append(real(**kw)) or seen[-1]
    )
    with (
        patch("fabricgym._infrastructure.workloads.traffic.TrafficRunner"),
        patch("fabricgym._application.orchestrator.RunOrchestrator"),
    ):
        try:
            execute_workload(**common_run_args(resolve_run_topology("localhost")))
        except (typer.Exit, SystemExit, Exception):  # noqa: BLE001 - only reaching the ctx matters
            pass
    assert seen, "the run never reached the workload"
    assert not (tmp_path / "fabric").exists()  # nothing written to any lab or library


def test_several_labs_names_the_builtin_not_its_model(tmp_path, monkeypatch, capsys):
    """A built-in run that needs a lab (a --credentials label) with several labs
    refuses; the message names the topology rather than dumping the model."""
    from fabricgym._cli.run_execution import _topology_hierarchy
    from tests.fabric_paths_helpers import pin, pinned_paths

    pin(
        monkeypatch,
        pinned_paths(tmp_path / "lib", tmp_path / "a" / "fabric", tmp_path / "b" / "fabric"),
    )
    with pytest.raises(typer.Exit):
        _topology_hierarchy(resolve_run_topology("localhost"))
    out = capsys.readouterr().out
    assert "built-in localhost is in no lab" in out and "DeployedNode" not in out


def test_a_file_named_localhost_in_the_cwd_does_not_replace_the_builtin(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "localhost").write_text("file_kind: deployed_topology\nname: other\n")
    t = resolve_run_topology("localhost")
    assert isinstance(t, DeployedTopology) and t.name == "localhost"


@pytest.mark.usefixtures("workload_pushes_otlp")
@pytest.mark.parametrize("credentials", ["creds", "creds.yaml"])
def test_credentials_on_localhost_with_several_labs_gives_builtin_advice(
    tmp_path, monkeypatch, capsys, credentials
):
    """The built-in is in no lab, so 'move it into a lab' is impossible advice; and
    any --credentials (label or file path) needs a lab, so neither form helps."""
    from tests.fabric_paths_helpers import pin, pinned_paths

    monkeypatch.chdir(tmp_path)
    (tmp_path / "creds.yaml").write_text("credentials: {}\n")
    pin(
        monkeypatch,
        pinned_paths(tmp_path / "lib", tmp_path / "a" / "fabric", tmp_path / "b" / "fabric"),
    )
    with pytest.raises(typer.Exit):
        execute_workload(
            **common_run_args(resolve_run_topology("localhost"), credentials=credentials)
        )
    out = " ".join(capsys.readouterr().out.split())
    assert "built-in localhost is in no lab" in out
    assert "needs no credentials" in out and "configure a single lab dir" in out
    assert "move it into a lab" not in out and "pass its label" not in out
