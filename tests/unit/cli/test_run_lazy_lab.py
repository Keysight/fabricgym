"""A run resolves a lab only when it needs one (docs/site/contributing/design/fabric-model.md)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import typer

import fabricgym._domain.workloads.runtime as runtime_mod
import fabricgym._infrastructure.telemetry.otel as otel_pkg
from fabricgym._application.impairments.ledger import Ledger, LedgerEntry, Owner
from fabricgym._cli.run import resolve_run_topology
from fabricgym._cli.run_execution import execute_workload
from tests.fabric_paths_helpers import pin, pinned_paths
from tests.unit.cli.helpers import common_run_args, write_deployed

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("workload_pushes_otlp")]


def _two_labs(tmp_path, monkeypatch):
    lab_a, lab_b = tmp_path / "lab-a" / "fabric", tmp_path / "lab-b" / "fabric"
    lab_a.mkdir(parents=True)
    lab_b.mkdir(parents=True)
    pin(monkeypatch, pinned_paths(tmp_path / "repo" / "fabric", lab_a, lab_b))
    return lab_a, lab_b


def _reach(monkeypatch, topology, **overrides):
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
            execute_workload(**common_run_args(topology, **overrides))
        except (typer.Exit, SystemExit, Exception):  # noqa: BLE001 - only reaching the ctx matters
            pass
    return seen


def _lab_files(tmp_path, *labs):
    return sorted(p for p in tmp_path.rglob("*") if any(lab in p.parents for lab in labs))


def test_deployed_topology_outside_labs_runs_without_a_lab(tmp_path, monkeypatch, capsys):
    lab_a, lab_b = _two_labs(tmp_path, monkeypatch)
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path / "results"))
    before = _lab_files(tmp_path, lab_a, lab_b)
    seen = _reach(monkeypatch, write_deployed(tmp_path, credentials=None, cred_ref=None))
    out = capsys.readouterr().out
    assert seen, out
    assert "outside every lab dir" not in out
    assert _lab_files(tmp_path, lab_a, lab_b) == before  # nothing written to any lab


def test_localhost_with_several_labs_reaches_the_workload(tmp_path, monkeypatch, capsys):
    lab_a, lab_b = _two_labs(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path / "results"))
    before = _lab_files(tmp_path, lab_a, lab_b)
    seen = _reach(monkeypatch, resolve_run_topology("localhost"))
    out = capsys.readouterr().out
    assert seen, out
    assert "outside every lab dir" not in out
    assert _lab_files(tmp_path, lab_a, lab_b) == before


def test_impairments_still_need_a_lab(tmp_path, monkeypatch, capsys):
    _two_labs(tmp_path, monkeypatch)
    imp = tmp_path / "imp.yaml"
    imp.write_text("impairments: []\n")
    topo = write_deployed(tmp_path, credentials=None, cred_ref=None)
    with pytest.raises(typer.Exit):
        execute_workload(**common_run_args(topo, impairments_file=imp))
    assert "outside every lab dir" in capsys.readouterr().out.replace("\n", " ")


def test_dangling_entry_blocks_a_lab_less_run(tmp_path, monkeypatch, capsys):
    lab_a, _ = _two_labs(tmp_path, monkeypatch)
    topo = write_deployed(tmp_path, credentials=None, cred_ref=None)
    from fabricgym._domain.fabric.deployed import DeployedTopology

    name = DeployedTopology.load_yaml(topo).name
    Ledger(lab_a, name).add(
        LedgerEntry(
            name="cap",
            kind="fabricgym.gpu-power-cap",
            restore_spec={},
            injected_ns=1,
            owner=Owner("elsewhere.example.com", 1, "", "old"),
        )
    )
    with pytest.raises(typer.Exit):
        execute_workload(**common_run_args(topo))
    out = capsys.readouterr().out.replace("\n", " ")
    assert "has impairments left applied" in out
    assert "outside every lab dir" not in out  # refused by the ledger, not the lab rule
