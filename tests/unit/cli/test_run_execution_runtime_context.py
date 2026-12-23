"""The CLI hands every workload runner the run's id (RuntimeContext.run_id)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import typer

import fabricgym._domain.workloads.runtime as runtime_mod
import fabricgym._infrastructure.telemetry.otel as otel_pkg
from fabricgym._cli.run_execution import execute_workload
from tests.unit.cli.helpers import common_run_args, write_deployed

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("workload_pushes_otlp")]


def test_cli_ctx_carries_the_run_dirs_name(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path / "results"))
    monkeypatch.setattr(otel_pkg, "OtelCollection", MagicMock())
    real_ctx = runtime_mod.RuntimeContext
    seen: list = []

    def capturing(**kwargs):
        ctx = real_ctx(**kwargs)
        seen.append(ctx)
        return ctx

    monkeypatch.setattr(runtime_mod, "RuntimeContext", capturing)
    topo_path = write_deployed(tmp_path, credentials=None, cred_ref=None)
    with patch("fabricgym._infrastructure.workloads.traffic.TrafficRunner"):
        with patch("fabricgym._application.orchestrator.RunOrchestrator"):
            try:
                execute_workload(**common_run_args(topo_path))
            except (typer.Exit, SystemExit, Exception):  # noqa: BLE001 - only the ctx matters
                pass

    assert seen, "execute_workload never built a RuntimeContext"
    ctx = seen[-1]
    assert ctx.run_id is not None
    assert ctx.run_id == ctx.artifacts_dir.parent.name


def test_cli_labels_the_collector_with_the_runs_own_marker(tmp_path, monkeypatch):
    """The managed collector's ``fabricgym.run`` label is this run's in-progress
    marker, so another installation sees the run end when the marker goes."""
    import fabricgym._infrastructure.telemetry.factory as factory_mod

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path / "results"))
    monkeypatch.setattr(otel_pkg, "OtelCollection", MagicMock())
    real_ctx = runtime_mod.RuntimeContext
    seen: list = []
    markers: list = []

    def capturing(**kwargs):
        ctx = real_ctx(**kwargs)
        seen.append(ctx)
        return ctx

    def factory(project_dir=None, run_marker=None):
        markers.append(run_marker)
        return MagicMock()

    monkeypatch.setattr(runtime_mod, "RuntimeContext", capturing)
    monkeypatch.setattr(factory_mod, "create_telemetry_manager", factory)
    topo_path = write_deployed(tmp_path, credentials=None, cred_ref=None)
    with patch("fabricgym._infrastructure.workloads.traffic.TrafficRunner"):
        with patch("fabricgym._application.orchestrator.RunOrchestrator"):
            try:
                execute_workload(**common_run_args(topo_path))
            except (typer.Exit, SystemExit, Exception):  # noqa: BLE001 - only the marker matters
                pass

    run_dir = seen[-1].artifacts_dir.parent
    assert markers == [run_dir.parent / f".in_progress.{run_dir.name}"]
