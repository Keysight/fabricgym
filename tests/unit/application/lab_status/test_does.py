"""Each `lab status` step says what it does on its pipeline's platform."""

from __future__ import annotations

from fabricgym._application.lab_status.does import step_does
from tests.unit.application.lab_status.helpers import lab_status, step


def test_containerlab_build_and_smoke(clab_min):
    p = lab_status(clab_min).pipelines[0]
    assert step(p, "build").does == (
        "Build turns specs/lab1.yaml into a containerlab topology, bound/lab1.yaml; "
        "nothing is started yet."
    )
    # three installed workloads are ready on this lab, so the smoke test is "the first test"
    assert step(p, "smoke").does == (
        "Smoke Test starts the containers and runs the first test between two hosts; "
        "it passes when traffic flows."
    )
    assert step(p, "deploy").does is None  # not-needed


def test_physical_discover_and_deploy(physical_complete):
    p = lab_status(physical_complete).pipelines[0]
    assert step(p, "discover").does == (
        "Discover reads the switches sites/lab1.yaml names and writes sites/lab1.discovered.yaml."
    )
    assert step(p, "deploy").does.startswith("Deploy pushes bound/lab1@lab1.yaml")


def test_unknown_deployer_gets_the_generic_sentence():
    assert (
        step_does(
            "deploy",
            "plugin-deployer",
            spec="specs/a.yaml",
            site="sites/a.yaml",
            bound="bound/a@a.yaml",
            deployed="deployed/a@a.yaml",
            discovered="sites/a.discovered.yaml",
            smoke_workload=None,
        )
        == "Deploy applies bound/a@a.yaml and writes deployed/a@a.yaml."
    )


def test_smoke_without_one_ready_fit_says_the_first_test():
    kw = {
        "spec": "s",
        "site": None,
        "bound": "b",
        "deployed": "d",
        "discovered": "x",
        "smoke_workload": None,
    }
    assert step_does("smoke", "physical", **kw) == (
        "Smoke Test runs the first test on the deployed lab; it passes when traffic flows."
    )
    assert step_does("details", "physical", **kw) == (
        "Fill in what the map marks missing or broken in the site."
    )


def test_every_open_step_has_does(two_pipelines_one_deployed):
    for p in lab_status(two_pipelines_one_deployed).pipelines:
        assert all(s.does for s in p.steps if s.state != "not-needed")
        assert all(s.does is None for s in p.steps if s.state == "not-needed")


def test_smoke_names_the_one_ready_workload():
    assert step_does(
        "smoke",
        "containerlab",
        spec="s",
        site=None,
        bound="b",
        deployed="d",
        discovered="x",
        smoke_workload="fabricgym.traffic",
    ).startswith("Smoke Test starts the containers and runs fabricgym.traffic between")
