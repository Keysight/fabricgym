"""FabricSpec authoring model.

`where`/`inventory`/gnmi-on-RoleConfig moved to SiteSpec (see
tests/unit/domain/fabric/test_site_spec.py) in the fabric/site split; the
chassis-block field-surface tests here now exercise `ChassisSpec` directly
since it's shared between FabricSpec's old home and SiteInventorySpec's new
one, and is otherwise structurally unchanged."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from fabricgym._domain.fabric.spec import ChassisSpec, FabricSpec, GnmiSpec, RoleConfig

_MINIMAL = {
    "fabric": "f",
    "topology": "clos",
    "size": {"spines": 2, "leaves": 2, "hosts_per_leaf": 2},
}


def test_minimal_fabric_spec_has_no_where_or_inventory():
    spec = FabricSpec.model_validate(
        {
            "fabric": "my-clos",
            "topology": "clos",
            "size": {"spines": 2, "leaves": 2, "hosts_per_leaf": 2},
        }
    )
    assert not hasattr(spec, "where")
    assert not hasattr(spec, "inventory")
    assert spec.roles == {}
    assert spec.nodes == {}


def test_role_config_has_no_gnmi_field():
    # gNMI is site plumbing now (SiteNodeSpec.gnmi); RoleConfig no longer
    # carries it, so a role's gnmi block is an unknown key.
    with pytest.raises(ValidationError):
        RoleConfig.model_validate(
            {
                "nos": "sonic",
                "version": "202012",
                "routing": "frr-bgp",
                "gnmi": {"port": 8080, "tls_mode": "mtls-verify", "credential_ref": "ca"},
            }
        )


def test_gnmi_spec_credentials_typo_is_rejected():
    # `credentials:` is a typo for `credential_ref:`. With extra='forbid' it
    # must fail loudly, not be silently dropped (which would leave mTLS gNMI
    # with no client cert).
    with pytest.raises(ValidationError):
        GnmiSpec.model_validate({"port": 8080, "credentials": "x"})


def test_unknown_top_level_key_is_rejected():
    with pytest.raises(ValidationError):
        FabricSpec.model_validate({**_MINIMAL, "inventoryy": {}})


def test_unknown_role_config_key_is_rejected():
    with pytest.raises(ValidationError):
        FabricSpec.model_validate({**_MINIMAL, "roles": {"leaf": {"noss": "sonic"}}})


def test_chassis_block_is_typed_with_full_surface():
    ch = ChassisSpec.model_validate(
        {
            "kind": "keysight-aresone",
            "host": "ares1.lab",
            "credentials": "ares-admin",
            "sysname": "ares1-xyz",
            "port_count": 8,
        }
    )
    assert ch.kind == "keysight-aresone"
    assert ch.host == "ares1.lab"
    assert ch.credentials == "ares-admin"
    assert ch.sysname == "ares1-xyz"
    assert ch.port_count == 8


def test_chassis_requires_kind_and_host():
    with pytest.raises(ValidationError):
        ChassisSpec.model_validate({"kind": "keysight-aresone"})  # no host


def test_chassis_typo_subkey_is_rejected():
    # `credential` is a typo for `credentials`; must fail loudly, not be dropped.
    with pytest.raises(ValidationError):
        ChassisSpec.model_validate(
            {"kind": "keysight-aresone", "host": "ares1.lab", "credential": "x"}
        )


def test_gnmi_spec_partial_then_to_config():
    partial = GnmiSpec.model_validate({"credential_ref": "x"})  # no port
    assert partial.port is None
    with pytest.raises(ValueError):
        partial.to_config()
    full = GnmiSpec.model_validate({"port": 8080, "credential_ref": "x"})
    cfg = full.to_config()
    assert cfg.port == 8080 and cfg.credential_ref == "x"
