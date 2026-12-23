"""`lab_status` steps: per pipeline, in order, each done, next, blocked or not needed."""

from __future__ import annotations

import pytest

from fabricgym._domain.fabric.deployed import DeploymentState
from tests.unit.application.lab_status.conftest import edit_yaml, write_deployed
from tests.unit.application.lab_status.helpers import lab_status, step

pytestmark = pytest.mark.unit

ORDER = ["shape", "first-test", "details", "discover", "build", "deploy", "smoke"]


def _states(p):
    return {s.id: s.state for s in p.steps}


def test_steps_come_in_order(clab_min):
    assert [s.id for s in lab_status(clab_min).pipelines[0].steps] == ORDER


def test_clab_min_is_at_build(clab_min):
    p = lab_status(clab_min).pipelines[0]
    assert _states(p) == {
        "shape": "done",
        "first-test": "done",
        "details": "done",
        "discover": "not-needed",
        "build": "next",
        "deploy": "not-needed",
        "smoke": "blocked",
    }
    assert step(p, "build").action == "producer"
    assert step(p, "smoke").blocked_by == "build"


def test_containerlab_smoke_is_next_once_built(clab_min):
    (clab_min / "fabric/bound").mkdir()
    (clab_min / "fabric/bound/lab1.yaml").write_text(
        "name: lab1\ntemplate: point_to_point\nparams: {}\nplatform: containerlab\n"
        "nodes: []\nlinks: []\n"
    )
    p = lab_status(clab_min).pipelines[0]
    assert (p.bound, p.deployed) == ("bound/lab1.yaml", None)
    assert _states(p)["build"] == "done"
    assert step(p, "smoke").state == "next" and step(p, "smoke").action == "smoke"


def test_steps_are_per_pipeline(two_pipelines_one_deployed):
    a, b = lab_status(two_pipelines_one_deployed).pipelines
    assert (a.fabric, b.fabric) == ("lab1", "lab2")
    assert step(a, "deploy").state == "done" and step(b, "deploy").state == "next"
    assert a.deployed == "deployed/lab1@lab1.yaml" and b.deployed is None
    assert step(a, "smoke").state == "next"
    assert step(b, "smoke").state == "blocked" and step(b, "smoke").blocked_by == "deploy"


def test_physical_complete_is_at_smoke(physical_complete):
    states = _states(lab_status(physical_complete).pipelines[0])
    assert states == dict.fromkeys(ORDER[:-1], "done") | {"smoke": "next"}


def test_destroyed_deploy_is_not_done(physical_complete):
    write_deployed(physical_complete, "lab1@lab1", state=DeploymentState.DESTROYED)
    assert step(lab_status(physical_complete).pipelines[0], "deploy").state == "next"


def test_deploy_of_an_older_bound_is_not_done(physical_complete):
    edit_yaml(physical_complete / "fabric/bound/lab1@lab1.yaml", lambda d: d.update(ssh_host="x"))
    assert step(lab_status(physical_complete).pipelines[0], "deploy").state == "next"


def test_deployed_pairs_by_hash_when_renamed(physical_complete):
    fabric = physical_complete / "fabric"
    (fabric / "deployed/lab1@lab1.yaml").rename(fabric / "deployed/renamed.yaml")
    p = lab_status(physical_complete).pipelines[0]
    assert p.deployed == "deployed/renamed.yaml" and step(p, "deploy").state == "done"


def test_stale_bound_means_build_is_next(physical_complete):
    def stale(path):
        return {"status": "stale", "reason": None}

    p = lab_status(physical_complete, bound_status=stale).pipelines[0]
    assert step(p, "build").state == "next"
    assert step(p, "deploy").state == "blocked" and step(p, "deploy").blocked_by == "build"


def test_adopted_bound_counts_as_built(physical_complete):
    p = lab_status(
        physical_complete, bound_status=lambda path: {"status": "adopted", "reason": None}
    ).pipelines[0]
    assert step(p, "build").state == "done"


def test_physical_discover_before_build(physical_complete):
    (physical_complete / "fabric/sites/lab1.discovered.yaml").unlink()
    p = lab_status(physical_complete).pipelines[0]
    assert step(p, "discover").state == "next" and step(p, "discover").action == "producer"
    # A bound file built before the discover is not done, nor is its deploy.
    assert step(p, "build").state == "blocked" and step(p, "build").blocked_by == "discover"
    assert step(p, "deploy").blocked_by == "discover"


def test_missing_details_block_later_steps(tgen_partial):
    p = lab_status(tgen_partial).pipelines[0]
    states = _states(p)
    assert states["shape"] == "done"
    # No installed workload drives a tgen-x chassis.
    assert states["first-test"] == "next" and step(p, "first-test").action is None
    assert states["details"] == "blocked" and step(p, "details").blocked_by == "first-test"


def test_details_action_is_the_scaffold(tgen_partial, fake_tgen_workload):
    edit_yaml(
        tgen_partial / "fabric/sites/tgen1.yaml",
        lambda d: d.update(plugins={"tgen": {"location": "10.0.0.1"}}),
    )
    p = lab_status(tgen_partial).pipelines[0]
    assert step(p, "first-test").state == "done"
    assert step(p, "details").state == "next" and step(p, "details").action == "scaffold"


def test_shape_needs_a_spec(physical_complete):
    (physical_complete / "fabric/specs/lab1.yaml").unlink()
    p = lab_status(physical_complete).pipelines[0]
    assert step(p, "shape").state == "next" and step(p, "shape").action == "scaffold"
    spec = next(n for n in p.needs if n.kind == "fabric-spec")
    assert spec.state == "missing"
    assert spec.scaffold == ["fabric", "init", "lab1", "--lab-dir", str(physical_complete)]
