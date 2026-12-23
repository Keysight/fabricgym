"""Tests confirming the binding's credential/control_address fields are gone and
loaders reject them with a migration error pointing at the inventory."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from fabricgym._domain.fabric.binding import NodeOverride, RoleBinding
from fabricgym._domain.fabric.graph import NodeRole


class TestNodeOverrideShape:
    def test_node_override_no_credentials_or_control_address_fields(self):
        with pytest.raises(ValidationError):
            NodeOverride.model_validate({"profile": "sonic-spine", "credentials": "x"})
        with pytest.raises(ValidationError):
            NodeOverride.model_validate({"profile": "sonic-spine", "control_address": "10.0.0.1"})

    def test_node_override_defaults_dict_still_works(self):
        override = NodeOverride.model_validate(
            {"profile": "sonic-spine", "defaults": {"mtu": 1500}}
        )
        assert override.defaults == {"mtu": 1500}


class TestRoleBindingMigrationErrors:
    def test_top_level_credentials_rejected(self):
        with pytest.raises(ValidationError) as excinfo:
            RoleBinding.model_validate(
                {
                    "defaults": {"spine": "sonic-spine"},
                    "credentials": "sonic-admin",
                }
            )
        msg = str(excinfo.value)
        assert "credentials" in msg
        assert "inventory" in msg.lower()

    def test_per_node_credentials_rejected(self):
        with pytest.raises(ValidationError) as excinfo:
            RoleBinding.model_validate(
                {
                    "defaults": {"spine": "sonic-spine"},
                    "overrides": {"spine0": {"profile": "sonic-spine", "credentials": "x"}},
                }
            )
        msg = str(excinfo.value)
        assert "credentials" in msg
        assert "inventory" in msg.lower()

    def test_per_node_control_address_rejected(self):
        with pytest.raises(ValidationError) as excinfo:
            RoleBinding.model_validate(
                {
                    "defaults": {"spine": "sonic-spine"},
                    "overrides": {
                        "spine0": {"profile": "sonic-spine", "control_address": "10.0.0.1"}
                    },
                }
            )
        msg = str(excinfo.value)
        assert "control_address" in msg
        assert "inventory" in msg.lower()


class TestRoleBindingSlimAccessorsRemoved:
    def test_credential_ref_for_no_longer_exists(self):
        binding = RoleBinding(defaults={NodeRole.SPINE: "sonic-spine"})
        assert not hasattr(binding, "credential_ref_for")
        assert not hasattr(binding, "control_address_for")
        assert not hasattr(binding, "credentials")
