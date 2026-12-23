"""`lab_status` edges: every reference a lab file makes, resolved or not."""

from __future__ import annotations

import pytest

from tests.unit.application.lab_status.conftest import edit_yaml
from tests.unit.application.lab_status.helpers import lab_status

pytestmark = pytest.mark.unit


def _edges(status, from_path):
    return {e.field: e for e in status.edges if e.from_path == from_path}


def test_site_edges_name_store_logins_and_platform(physical_complete):
    edges = _edges(lab_status(physical_complete), "sites/lab1.yaml")
    assert edges["credentials"].to_path == "credentials/lab1.yaml"
    assert edges["credentials"].resolved and edges["credentials"].to_entry is None
    login = edges["nodes/leaf2/gnmi/credential_ref"]
    assert (login.to_path, login.to_entry, login.resolved) == (
        "credentials/lab1.yaml",
        "leaf-gnmi",
        True,
    )
    assert edges["where"].to_path == "platforms/physical.yaml" and edges["where"].resolved


def test_bound_file_edges_too(physical_complete):
    edges = _edges(lab_status(physical_complete), "bound/lab1@lab1.yaml")
    assert edges["credentials"].resolved


def test_unresolved_edges_still_name_their_target(tgen_partial):
    edges = _edges(lab_status(tgen_partial), "sites/tgen1.yaml")
    assert edges["credentials"].to_path == "credentials/lab-store.yaml"
    assert not edges["credentials"].resolved
    chassis = edges["inventory/chassis/credentials"]
    assert (chassis.to_entry, chassis.resolved) == ("tgen-admin", False)


def test_profile_reference_from_spec(clab_min):
    spec = clab_min / "fabric/specs/lab1.yaml"
    edit_yaml(spec, lambda d: d["roles"]["host"].update(profile="host-tuned"))
    status = lab_status(clab_min)
    edge = _edges(status, "specs/lab1.yaml")["roles/host/profile"]
    assert (edge.to_path, edge.resolved) == ("profiles/host-tuned.yaml", False)
    missing = [n for n in status.pipelines[0].needs if n.kind == "profile"]
    assert [(n.state, n.field) for n in missing] == [("missing", "roles/host/profile")]
    (clab_min / "fabric/profiles").mkdir()
    (clab_min / "fabric/profiles/host-tuned.yaml").write_text("kind: linux\n")
    assert _edges(lab_status(clab_min), "specs/lab1.yaml")["roles/host/profile"].resolved


def test_edges_are_sorted_and_unique(physical_complete):
    edges = lab_status(physical_complete).edges
    keys = [(e.from_path, e.field) for e in edges]
    assert keys == sorted(set(keys))
