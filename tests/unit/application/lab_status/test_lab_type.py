"""`lab_status` names each pipeline's lab type, a lab with none, and why a file is unused."""

from __future__ import annotations

from fabricgym._application.lab_status import lab_type_blockers
from fabricgym._application.lab_status.models import NoLabType
from tests.unit.application.lab_status.conftest import edit_yaml
from tests.unit.application.lab_status.helpers import lab_status


def test_an_empty_lab_has_no_lab_type(empty_lab):
    s = lab_status(empty_lab)
    assert s.no_lab_type == NoLabType(reason="the lab has no spec to read it from")
    assert s.format == 2


def test_a_stray_containerlab_site_is_unused_with_why(stray_clab_site):
    s = lab_status(stray_clab_site)
    assert s.no_lab_type is not None and s.pipelines == []
    (u,) = s.unpaired
    assert u.path == "sites/clab.yaml"
    assert u.why == "containerlab labs need no site file; they build on the built-in local site"
    assert lab_type_blockers(s) == [
        "sites/clab.yaml is not used in any pipeline; remove it or pair it first"
    ]


def test_a_spec_only_lab_is_containerlab(clab_min):
    s = lab_status(clab_min)
    assert s.no_lab_type is None
    (p,) = s.pipelines
    assert (p.lab_type, p.lab_type_title) == ("containerlab+linux-host", "Try it on this machine")
    assert lab_type_blockers(s) == ["the lab already has a lab type"]


def test_physical_pipeline_lab_type(physical_complete):
    assert lab_status(physical_complete).pipelines[0].lab_type == "physical+linux-host"


def test_a_physical_unused_site_has_no_why(stray_clab_site):
    edit_yaml(stray_clab_site / "fabric/sites/clab.yaml", lambda d: d.update(where="physical"))
    assert lab_status(stray_clab_site).unpaired[0].why is None
