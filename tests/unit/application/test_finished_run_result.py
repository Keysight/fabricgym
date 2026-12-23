"""finished_run(result=..., workload=...) writes the manifest a real run commits."""

import json
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import pytest

from fabricgym import testing
from fabricgym._application.orchestrator import ResultsRepository, RunOrchestrator
from fabricgym._domain.results import WorkloadMetrics
from fabricgym._domain.run import Run
from fabricgym._domain.workloads.registry import (
    ArtifactSpec,
    WorkloadCapability,
    WorkloadCategory,
    WorkloadDefinition,
    default_registry,
)
from fabricgym._infrastructure.workloads.process_log import WorkloadResult

pytestmark = pytest.mark.unit

_PLUGINS = {"plugins": {"acme.gen": {"k": 1}}}


def _workload() -> WorkloadDefinition:
    return WorkloadDefinition(
        vendor="acme",
        name="gen",
        description="test workload",
        provides=[WorkloadCapability(category=WorkloadCategory.BANDWIDTH)],
        params=[],
        runner_factory=lambda ctx: cast(Any, None),
        artifacts=[ArtifactSpec(slug="uuid", name="Session")],
    )


def _result() -> WorkloadResult:
    return WorkloadResult(
        metrics=WorkloadMetrics(jct_seconds=2.5, throughput_gbps=10.0, artifacts={"uuid": "abc"}),
        manifest_artifacts=_PLUGINS,
    )


def _manifest(run_dir: Path) -> dict[str, Any]:
    manifest: dict[str, Any] = json.loads((run_dir / "manifest.json").read_text())
    return manifest


def test_result_manifest_matches_a_real_run(
    minimal_topology, traffic_workload, tmp_path, monkeypatch
) -> None:
    workload = _workload()
    monkeypatch.setattr(default_registry, "get", lambda name: workload)
    runner = Mock()
    runner.run.return_value = _result()
    storage = Mock(spec=ResultsRepository)
    storage.save.return_value = tmp_path
    real = RunOrchestrator(workload_runner=runner, storage=storage).execute(
        Run(name="trial-a", topology=minimal_topology, workload=traffic_workload)
    )
    real_dir = tmp_path / "real"
    real.save_to_directory(real_dir)

    # A real run stamps no "workload" tag itself; the caller supplies it.
    fake_dir = testing.finished_run(
        tmp_path, "fake", tags={"workload": "traffic"}, result=_result(), workload=workload
    )

    real_m, fake_m = _manifest(real_dir), _manifest(fake_dir)
    assert fake_m["plugin_artifacts"] == real_m["plugin_artifacts"] != {}
    assert fake_m["artifacts"]["plugins"] == real_m["artifacts"]["plugins"] == _PLUGINS["plugins"]
    assert fake_m["plugin_owners"] == real_m["plugin_owners"]
    assert fake_m["metrics"] == real_m["metrics"]
    assert fake_m["tags"]["workload"] == "traffic"


def test_result_none_unchanged(tmp_path) -> None:
    manifest = _manifest(testing.finished_run(tmp_path, "r1"))
    assert manifest == {
        "schema_version": manifest["schema_version"],
        "run_id": "r1",
        "timestamp": "2026-10-01T10:00:00+00:00",
        "git_sha": "abc123",
        "tags": {"workload": "demo", "fabric": "lab", "descriptive_name": "r1-name"},
        "timing": {
            "start_time": "2026-10-01T10:00:00+00:00",
            "end_time": "2026-10-01T10:05:00+00:00",
        },
        "metrics": {},
    }


def test_result_accepts_bare_metrics(tmp_path) -> None:
    metrics = WorkloadMetrics(jct_seconds=2.5, throughput_gbps=10.0)
    manifest = _manifest(testing.finished_run(tmp_path, "r1", result=metrics))
    assert manifest["metrics"] != {}
    assert manifest["run_id"] == "r1"


def test_result_without_workload_drops_plugin_artifacts(tmp_path) -> None:
    manifest = _manifest(testing.finished_run(tmp_path, "r1", result=_result()))
    assert not manifest.get("plugin_artifacts")
    assert manifest["metrics"] != {}
