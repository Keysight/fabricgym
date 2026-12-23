"""`lab_status` smoke runs: a pipeline's newest `smoke=true` run, matched by topology source."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from fabricgym._domain.workloads.registry import (
    TrafficVerdict,
    WorkloadDefinition,
    WorkloadRegistry,
)
from tests.unit.application.lab_status.conftest import edit_yaml
from tests.unit.application.lab_status.helpers import lab_status, step

pytestmark = pytest.mark.unit

DEPLOYED_AT = "2026-11-24T00:00:00+00:00"
FLOWED = {"type": "single", "sweep_results": [], "raw_metrics": {"throughput_gbps": 40.0}}


def add_run(
    results: Path,
    stamp: str,
    lab: Path,
    *,
    tags: dict | None = None,
    metrics: dict | None = None,
    valid: bool = True,
    path: str = "deployed/lab1@lab1.yaml",
    deployed_at: str | None = DEPLOYED_AT,
    lab_dir: str | None = None,
    run_id: int = 1,
) -> None:
    run_dir = results / "runs" / stamp
    run_dir.mkdir(parents=True)
    manifest = {
        "id": run_id,
        "run_id": stamp,
        "timestamp": f"{stamp}+00:00",
        "tags": {"smoke": True, "workload": "fabricgym.traffic"} if tags is None else tags,
        "metrics": FLOWED if metrics is None else metrics,
        "validation": {"status": "VALID" if valid else "INVALID", "errors": [] if valid else ["x"]},
        "topology": {
            "name": "lab1",
            "source": {
                "lab_dir": lab_dir or os.path.abspath(lab),
                "path": path,
                "deployed_at": deployed_at,
            },
        },
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest))


@pytest.fixture
def results(tmp_path: Path) -> Path:
    return tmp_path / "results"


def smoke(lab: Path, results: Path):
    p = lab_status(lab, results_root=results).pipelines[0]
    return p, p.smoke


def test_no_runs_no_smoke(physical_complete, results):
    p, s = smoke(physical_complete, results)
    assert s is None
    assert step(p, "smoke").state == "next"


def test_passed_smoke_is_done(physical_complete, results):
    add_run(results, "2026-11-24T01-00-00", physical_complete, run_id=7)
    p, s = smoke(physical_complete, results)
    assert (s.run_id, s.result_id, s.workload) == ("2026-11-24T01-00-00", 7, "fabricgym.traffic")
    assert s.completed and s.traffic and s.current_deploy
    assert s.when == "2026-11-24T01-00-00+00:00"
    assert step(p, "smoke").state == "done"


def test_smoke_matches_by_source_not_name(physical_complete, results):
    add_run(results, "2026-11-24T01-00-00", physical_complete, lab_dir="/elsewhere/lab", run_id=1)
    add_run(results, "2026-11-24T02-00-00", physical_complete, path="deployed/other.yaml", run_id=2)
    p, s = smoke(physical_complete, results)
    assert s is None
    assert step(p, "smoke").state == "next"


def test_run_without_source_ignored(physical_complete, results):
    add_run(results, "2026-11-24T01-00-00", physical_complete)
    m = results / "runs/2026-11-24T01-00-00/manifest.json"
    data = json.loads(m.read_text())
    data["topology"]["source"] = None
    m.write_text(json.dumps(data))
    assert smoke(physical_complete, results)[1] is None


def test_untagged_run_ignored(physical_complete, results):
    add_run(results, "2026-11-24T01-00-00", physical_complete, tags={"workload": "traffic"})
    add_run(results, "2026-11-24T02-00-00", physical_complete, tags={"smoke": False}, run_id=2)
    p, s = smoke(physical_complete, results)
    assert s is None
    assert step(p, "smoke").state == "next"


def test_failed_run_not_done(physical_complete, results):
    add_run(results, "2026-11-24T01-00-00", physical_complete, valid=False)
    p, s = smoke(physical_complete, results)
    assert not s.completed and not s.traffic
    assert s.reason == "the run recorded validation errors"
    assert step(p, "smoke").state == "next"
    assert step(p, "smoke").reason == s.reason


def test_completed_without_traffic_not_done(physical_complete, results):
    zero = {**FLOWED, "raw_metrics": {"throughput_gbps": 0.0}}
    add_run(results, "2026-11-24T01-00-00", physical_complete, metrics=zero)
    p, s = smoke(physical_complete, results)
    assert s.completed and not s.traffic
    assert s.reason == "throughput_gbps is 0"
    assert step(p, "smoke").state == "next"
    assert step(p, "smoke").reason == "throughput_gbps is 0"


def test_newest_run_wins(physical_complete, results):
    add_run(results, "2026-11-24T01-00-00", physical_complete, run_id=1)
    zero = {**FLOWED, "raw_metrics": {"throughput_gbps": 0.0}}
    add_run(results, "2026-11-24T02-00-00", physical_complete, metrics=zero, run_id=2)
    assert smoke(physical_complete, results)[1].result_id == 2


@pytest.fixture
def ranks_workload(monkeypatch) -> str:
    from fabricgym._application.lab_status import first_test

    real = first_test._registry
    defn = WorkloadDefinition(
        vendor="acme",
        name="ranks",
        description="",
        provides=[],
        params=[],
        runner_factory=lambda ctx: None,  # type: ignore[arg-type,return-value]
        traffic_check=lambda m: TrafficVerdict(True, "ranks finished"),
    )

    def _registry() -> WorkloadRegistry:
        reg = real()
        reg.register(defn)
        return reg

    monkeypatch.setattr(first_test, "_registry", _registry)
    return defn.qualified_name


def test_plugin_traffic_check_used(physical_complete, results, ranks_workload):
    zero = {**FLOWED, "raw_metrics": {"throughput_gbps": 0.0}}
    add_run(
        results,
        "2026-11-24T01-00-00",
        physical_complete,
        metrics=zero,
        tags={"smoke": True, "workload": ranks_workload},
    )
    p, s = smoke(physical_complete, results)
    assert s.traffic and s.reason == "ranks finished"
    assert step(p, "smoke").state == "done"


def test_unknown_workload_uses_default_check(physical_complete, results):
    add_run(
        results,
        "2026-11-24T01-00-00",
        physical_complete,
        tags={"smoke": True, "workload": "gone.workload"},
    )
    assert smoke(physical_complete, results)[1].traffic


def test_redeploy_marks_earlier(physical_complete, results):
    add_run(results, "2026-11-24T01-00-00", physical_complete)
    edit_yaml(
        physical_complete / "fabric/deployed/lab1@lab1.yaml",
        lambda d: d.update(deployed_at="2026-11-25T00:00:00+00:00"),
    )
    p, s = smoke(physical_complete, results)
    assert s.completed and s.traffic and not s.current_deploy
    st = step(p, "smoke")
    assert (st.state, st.blocked_by) == ("next", None)
    assert st.reason == "passed on an earlier deploy"


def _clab_bound(lab: Path) -> None:
    (lab / "fabric/bound").mkdir()
    (lab / "fabric/bound/lab1.yaml").write_text(
        "name: lab1\ntemplate: point_to_point\nparams: {}\nplatform: containerlab\n"
        "nodes: []\nlinks: []\n"
    )


def test_clab_run_matches_the_bound_file(clab_min, results):
    _clab_bound(clab_min)
    add_run(results, "2026-11-24T01-00-00", clab_min, path="bound/lab1.yaml")
    p, s = smoke(clab_min, results)
    assert s is not None and s.current_deploy
    assert step(p, "smoke").state == "done"


@pytest.mark.parametrize("recorded", ["bound/lab1.yaml", "deployed/lab1.yaml"])
def test_clab_run_on_a_hand_deployed_lab_matches_either_file(clab_min, results, recorded):
    """`run -t lab1` resolves to the deployed file once there is one, and records it."""
    from tests.unit.application.lab_status.conftest import write_deployed

    _clab_bound(clab_min)
    write_deployed(clab_min, "lab1")
    add_run(results, "2026-11-24T01-00-00", clab_min, path=recorded)
    p, s = smoke(clab_min, results)
    assert s is not None and s.current_deploy
    assert step(p, "smoke").state == "done"


def test_physical_run_on_the_bound_file_does_not_count(physical_complete, results):
    add_run(results, "2026-11-24T01-00-00", physical_complete, path="bound/lab1@lab1.yaml")
    assert smoke(physical_complete, results)[1] is None


def test_no_results_root_reads_nothing(physical_complete):
    assert lab_status(physical_complete).pipelines[0].smoke is None


def test_missing_results_dir_is_no_smoke(physical_complete, tmp_path):
    assert smoke(physical_complete, tmp_path / "nowhere")[1] is None
