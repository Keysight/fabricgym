from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from fabricgym._domain.fabric.site import (
    LOCAL_SITE,
    SiteInventorySpec,
    SiteSpec,
    load_site_spec,
)


def test_local_site_is_containerlab():
    assert LOCAL_SITE.site == "local"
    assert LOCAL_SITE.where == "containerlab"
    assert LOCAL_SITE.inventory is None


def test_site_spec_parses_positional_and_map_inventory():
    spec = SiteSpec.model_validate(
        {
            "site": "mylab",
            "where": "physical",
            "inventory": {
                "credentials": "sonic-admin",
                "spines": ["spine-a.example.com", "spine-b.example.com"],
                "leaves": {"leaf1": "leaf-a.example.com", "leaf2": "leaf-b.example.com"},
                "cables": [{"a": ["spine1", "Ethernet96"], "b": ["leaf2", "Ethernet96"]}],
            },
            "nodes": {"leaf2": {"gnmi": {"port": 8080, "tls_mode": "mtls-verify"}}},
            "addressing": {"mode": "adopt"},
        }
    )
    assert isinstance(spec.inventory, SiteInventorySpec)
    assert spec.inventory.spines == ["spine-a.example.com", "spine-b.example.com"]
    assert spec.inventory.leaves == {"leaf1": "leaf-a.example.com", "leaf2": "leaf-b.example.com"}
    assert spec.nodes["leaf2"].gnmi.port == 8080
    assert spec.addressing.mode == "adopt"


def test_site_spec_rejects_unknown_keys():
    with pytest.raises(Exception, match="extra"):
        SiteSpec.model_validate({"site": "x", "wheer": "physical"})


def test_site_rejects_mgmt_base():
    with pytest.raises(ValidationError, match="mgmt_base"):
        SiteSpec.model_validate(
            {"site": "x", "addressing": {"mode": "allocate", "mgmt_base": "192.0.2.0/24"}}
        )


def test_site_addressing_mode_vocabulary():
    with pytest.raises(ValueError, match="mode"):
        SiteSpec.model_validate({"site": "x", "addressing": {"mode": "explicit"}})


def test_load_site_spec_resolves_label_from_sites_dir(tmp_path: Path):
    sites = tmp_path / "sites"
    sites.mkdir()
    (sites / "mylab.yaml").write_text(yaml.safe_dump({"site": "mylab", "where": "physical"}))
    spec = load_site_spec("mylab", read_dirs=[tmp_path])
    assert spec.where == "physical"


def test_load_site_spec_name_must_match_stem(tmp_path: Path):
    sites = tmp_path / "sites"
    sites.mkdir()
    (sites / "mylab.yaml").write_text(yaml.safe_dump({"site": "other"}))
    with pytest.raises(ValueError, match="must match file stem"):
        load_site_spec("mylab", read_dirs=[tmp_path])


def test_load_site_spec_local_never_touches_disk():
    assert load_site_spec("local", read_dirs=[]) is LOCAL_SITE
