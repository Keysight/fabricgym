"""`lab_status` needs: what each pipeline's platform needs, present, missing or broken."""

from __future__ import annotations

import pytest

from fabricgym._application.lab_status.needs import (
    PLATFORM_NEEDS,
    RULE_PHRASES,
    UNPHRASED,
    PlatformNeeds,
    needs_for,
)
from tests.unit.application.lab_status.conftest import edit_yaml
from tests.unit.application.lab_status.helpers import lab_status, need, step, tree_snapshot

pytestmark = pytest.mark.unit


def test_clab_min_needs_only_spec(clab_min):
    p = lab_status(clab_min).pipelines[0]
    assert (p.fabric, p.site) == ("lab1", "local")
    assert [s.state for s in p.steps if s.id == "discover"] == ["not-needed"]
    assert all(n.state == "present" for n in p.needs)
    assert [n.kind for n in p.needs] == ["fabric-spec"]


def test_physical_complete_needs_are_all_present(physical_complete):
    p = lab_status(physical_complete).pipelines[0]
    assert {n.state for n in p.needs} == {"present"}
    kinds = {(n.kind, n.field) for n in p.needs}
    assert ("credentials", "credentials") in kinds
    assert ("credentials", "inventory/credentials") in kinds
    assert ("credentials", "nodes/leaf2/gnmi/credential_ref") in kinds
    assert ("site", "inventory") in kinds
    assert ("platform", "where") in kinds


def test_missing_store_is_missing_with_scaffold(tgen_partial):
    status = lab_status(tgen_partial)
    n = need(status, kind="credentials", field="credentials")
    assert n.state == "missing" and n.scaffold[:2] == ["credentials", "init"]
    assert n.scaffold == ["credentials", "init", "lab-store", "--lab-dir", str(tgen_partial)]
    assert n.path == "credentials/lab-store.yaml"
    assert "lab-store" in n.reason and "does not exist" in n.reason
    # The logins inside a store that does not exist are not checked one by one.
    assert not [x for p in status.pipelines for x in p.needs if x.field == "inventory/credentials"]


def test_login_absent_from_store_is_broken(physical_missing_login):
    n = need(lab_status(physical_missing_login), field="inventory/chassis/credentials")
    assert n.state == "broken" and "tgen-admin" in n.reason and "lab1" in n.reason
    assert n.kind == "credentials" and n.path == "credentials/lab1.yaml"


@pytest.mark.parametrize("login", ["", "CHANGE-ME"])
def test_an_unset_login_is_missing_on_its_field(physical_complete, login):
    edit_yaml(
        physical_complete / "fabric/sites/lab1.yaml",
        lambda d: d["inventory"].update(credentials=login),
    )
    p = lab_status(physical_complete).pipelines[0]
    n = need(lab_status(physical_complete), field="inventory/credentials")
    assert (n.kind, n.state, n.path) == ("site", "missing", "sites/lab1.yaml")
    assert "CHANGE-ME" not in n.reason
    assert step(p, "details").state != "done"


def test_an_empty_chassis_host_and_login_are_missing(physical_missing_login):
    def _blank(d):
        d["inventory"]["chassis"].update(host="", credentials="")

    edit_yaml(physical_missing_login / "fabric/sites/lab1.yaml", _blank)
    status = lab_status(physical_missing_login)
    host = need(status, field="inventory/chassis/host")
    login = need(status, field="inventory/chassis/credentials")
    assert host.state == login.state == "missing"
    assert host.kind == login.kind == "site"
    assert step(status.pipelines[0], "details").state != "done"


def test_a_set_chassis_host_is_present(physical_missing_login):
    assert need(lab_status(physical_missing_login), field="inventory/chassis/host").state == (
        "present"
    )


def test_physical_site_names_no_store(physical_complete):
    edit_yaml(physical_complete / "fabric/sites/lab1.yaml", lambda d: d.pop("credentials"))
    n = need(lab_status(physical_complete), kind="credentials", field="credentials")
    assert n.state == "missing" and n.path is None and "credential store" in n.reason


def test_physical_needs_an_inventory(physical_complete):
    edit_yaml(physical_complete / "fabric/sites/lab1.yaml", lambda d: d.pop("inventory"))
    n = need(lab_status(physical_complete), field="inventory")
    assert n.state == "missing" and n.path == "sites/lab1.yaml"


def test_broken_store_is_broken(physical_complete):
    (physical_complete / "fabric/credentials/lab1.yaml").write_text(
        "credentials:\n  x: { method: carrier-pigeon }\n"
    )
    n = need(lab_status(physical_complete), kind="credentials", field="credentials")
    assert n.state == "broken" and "`method`" in n.reason
    assert "carrier-pigeon" not in n.reason  # never a store's values


def test_nic_host_needs_ssh_host(clab_min):
    fabric = clab_min / "fabric"
    (fabric / "sites").mkdir()
    (fabric / "sites" / "nic1.yaml").write_text("site: nic1\nwhere: nic-host\n")
    status = lab_status(clab_min)
    n = need(status, field="ssh_host")
    assert n.state == "missing" and n.kind == "site" and n.path == "sites/nic1.yaml"
    (fabric / "sites" / "nic1.yaml").write_text('site: nic1\nwhere: nic-host\nssh_host: ""\n')
    assert need(lab_status(clab_min), field="ssh_host").state == "missing"
    (fabric / "sites" / "nic1.yaml").write_text("site: nic1\nwhere: nic-host\nssh_host: 10.0.0.1\n")
    assert need(lab_status(clab_min), field="ssh_host").state == "present"


def test_unknown_platform_is_missing(clab_min):
    fabric = clab_min / "fabric"
    (fabric / "sites").mkdir()
    (fabric / "sites" / "lab1.yaml").write_text("site: lab1\nwhere: moonbase\n")
    n = need(lab_status(clab_min), kind="platform")
    assert n.state == "missing" and n.path == "platforms/moonbase.yaml"


def test_invalid_site_is_broken(tgen_partial):
    (tgen_partial / "fabric/sites/tgen1.yaml").write_text(
        "site: tgen1\nwhere: physical\nbogus: 1\n"
    )
    n = need(lab_status(tgen_partial), kind="site")
    assert n.state == "broken" and "bogus" in n.reason
    p = lab_status(tgen_partial).pipelines[0]
    assert p.first_test == [] and step(p, "details").state != "done"


def test_rules_are_keyed_by_deployer():
    assert set(PLATFORM_NEEDS) == {"containerlab", "physical", "nic-host"}
    assert needs_for("physical").discover and needs_for("physical").credentials
    assert not needs_for("containerlab").deploy_step
    assert needs_for("nic-host").ssh_host
    # A platform an installed plugin adds asks for nothing core does not know about.
    assert needs_for("acme-cloud") == needs_for("unknown")


def test_unpaired_specs_and_sites_are_listed(tgen_partial):
    fabric = tgen_partial / "fabric"
    (fabric / "specs" / "spare.yaml").write_text("fabric: spare\ntopology: clos\n")
    (fabric / "sites" / "spare-site.yaml").write_text("site: spare-site\nwhere: physical\n")
    (fabric / "sites" / "other.yaml").write_text("site: other\nwhere: physical\n")
    status = lab_status(tgen_partial)
    assert [(p.fabric, p.site) for p in status.pipelines] == [("tgen1", "tgen1")]
    unpaired = {n.path: n for n in status.unpaired}
    assert set(unpaired) == {"specs/spare.yaml", "sites/spare-site.yaml", "sites/other.yaml"}
    assert all(n.state == "present" and n.reason for n in unpaired.values())


def test_status_writes_nothing(physical_complete):
    before = tree_snapshot(physical_complete)
    lab_status(physical_complete)
    assert tree_snapshot(physical_complete) == before


def test_every_rule_a_user_fills_in_has_a_phrase():
    fields = set(PlatformNeeds.__dataclass_fields__)
    assert fields - UNPHRASED == set(RULE_PHRASES)


def test_containerlab_needs_no_site_file():
    assert needs_for("containerlab").site_file is False
    assert needs_for("physical").site_file is True
    assert needs_for("some-plugin-deployer").site_file is True
