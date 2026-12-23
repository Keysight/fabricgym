"""`lab_status` contract additions: endpoint and platform, declared drives, step reasons, warnings."""

from __future__ import annotations

import pytest

from fabricgym._domain.workloads.registry import WorkloadDefinition, WorkloadRegistry
from tests.unit.application.lab_status.helpers import fit, lab_status, step

pytestmark = pytest.mark.unit


def test_pipeline_names_its_endpoint_and_platform(clab_min, tgen_partial):
    p = lab_status(clab_min).pipelines[0]
    assert (p.endpoint, p.platform) == ("linux-host", "containerlab")
    p = lab_status(tgen_partial).pipelines[0]
    assert (p.endpoint, p.platform) == ("tgen-x", "physical-l2")


def test_an_invalid_site_still_names_its_shape(tgen_partial):
    site = tgen_partial / "fabric/sites/tgen1.yaml"
    site.write_text(site.read_text() + "bogus: 1\n")
    p = lab_status(tgen_partial).pipelines[0]
    assert (p.endpoint, p.platform) == ("tgen-x", "physical-l2")


@pytest.fixture
def undeclared_workload(monkeypatch) -> str:
    from fabricgym._application.lab_status import first_test

    real = first_test._registry
    defn = WorkloadDefinition(
        vendor="acme",
        name="plain",
        description="",
        provides=[],
        params=[],
        runner_factory=lambda ctx: None,  # type: ignore[arg-type,return-value]
    )

    def _registry() -> WorkloadRegistry:
        reg = real()
        reg.register(defn)
        return reg

    monkeypatch.setattr(first_test, "_registry", _registry)
    return defn.qualified_name


def test_a_fit_says_whether_it_declared_its_drives(clab_min, undeclared_workload):
    status = lab_status(clab_min)
    assert fit(status, "fabricgym.traffic").declared_drives
    assert not fit(status, undeclared_workload).declared_drives


def test_build_step_carries_build_status_reason(clab_min):
    (clab_min / "fabric/bound").mkdir()
    (clab_min / "fabric/bound/lab1.yaml").write_text(
        "name: lab1\ntemplate: point_to_point\nparams: {}\nplatform: containerlab\n"
        "nodes: []\nlinks: []\n"
    )

    def error(path):
        return {"status": "error", "reason": "template 'nope' is not installed"}

    s = step(lab_status(clab_min, bound_status=error).pipelines[0], "build")
    assert s.state == "next" and "template 'nope' is not installed" in s.reason
    assert "error" in s.reason


def test_open_steps_explain_themselves(tgen_partial, physical_complete):
    p = lab_status(tgen_partial).pipelines[0]
    assert "tgen-x" in step(p, "first-test").reason
    assert "physical-l2" in step(p, "first-test").reason
    assert step(p, "shape").reason is None  # done steps carry none
    (physical_complete / "fabric/sites/lab1.discovered.yaml").unlink()
    p = lab_status(physical_complete).pipelines[0]
    assert step(p, "discover").reason and step(p, "build").blocked_by == "discover"


def test_deploy_reason_names_a_destroyed_deploy(physical_complete):
    from fabricgym._domain.fabric.deployed import DeploymentState
    from tests.unit.application.lab_status.conftest import write_deployed

    write_deployed(physical_complete, "lab1@lab1", state=DeploymentState.DESTROYED)
    assert "destroyed" in step(lab_status(physical_complete).pipelines[0], "deploy").reason


def test_plugin_load_failures_are_warnings(clab_min, monkeypatch):
    from fabricgym._application.lab_status import first_test

    real = first_test._registry

    def _registry() -> WorkloadRegistry:
        reg: WorkloadRegistry = real()
        reg.load_failures["acme-broken"] = "ImportError: no module named acme"
        return reg

    monkeypatch.setattr(first_test, "_registry", _registry)
    warnings = lab_status(clab_min).warnings
    assert any("acme-broken" in w and "no module named acme" in w for w in warnings)


def test_an_unreadable_deployed_file_is_a_warning(physical_complete):
    (physical_complete / "fabric/deployed/lab1@lab1.yaml").write_text("state: [\n")
    status = lab_status(physical_complete)
    assert any("deployed/lab1@lab1.yaml" in w for w in status.warnings)
    assert step(status.pipelines[0], "deploy").state == "next"


def test_a_clean_lab_has_no_warnings(clab_min):
    # Plugin load failures depend on the venv; the lab's own files raise none.
    warnings = lab_status(clab_min).warnings
    assert [w for w in warnings if not w.startswith("workload plugin ")] == []


def test_safe_error_drops_values():
    import yaml
    from pydantic import BaseModel, ValidationError

    from fabricgym._application.lab_status.references import safe_error

    try:
        yaml.safe_load("a:\n  b: hunter2: x\n")
    except yaml.YAMLError as exc:
        text = safe_error(exc)
    assert "hunter2" not in text and "line 2" in text

    class M(BaseModel):
        x: int

    try:
        M.model_validate({"x": "hunter2"})
    except ValidationError as exc:
        text = safe_error(exc)
    assert "hunter2" not in text and "x" in text and "int_parsing" in text
    assert safe_error(ValueError("hunter2")) == "ValueError"


def test_settings_errors_quote_no_values(tgen_partial, fake_tgen_workload):
    from tests.unit.application.lab_status.conftest import edit_yaml

    edit_yaml(
        tgen_partial / "fabric/sites/tgen1.yaml",
        lambda d: d.update(plugins={"tgen": {"location": "x", "speed": ["hunter2"]}}),
    )
    status = lab_status(tgen_partial)
    assert "hunter2" not in status.model_dump_json()
