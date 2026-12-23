import pytest

from fabricgym._domain.fabric.binding import NodeOverride, RoleBinding
from fabricgym._domain.fabric.graph import NodeRole


class TestRoleBinding:
    def test_lookup_default(self):
        binding = RoleBinding(
            defaults={
                NodeRole.SPINE: "sonic-spine",
                NodeRole.LEAF: "sonic-leaf",
                NodeRole.HOST: "linux-netshoot",
            },
        )
        assert binding.profile_for("spine1", NodeRole.SPINE) == "sonic-spine"
        assert binding.profile_for("host1", NodeRole.HOST) == "linux-netshoot"

    def test_lookup_with_override(self):
        binding = RoleBinding(
            defaults={
                NodeRole.SPINE: "sonic-spine",
                NodeRole.LEAF: "sonic-leaf",
                NodeRole.HOST: "linux-netshoot",
            },
            overrides={"leaf3": NodeOverride(profile="eos-leaf")},
        )
        assert binding.profile_for("leaf1", NodeRole.LEAF) == "sonic-leaf"
        assert binding.profile_for("leaf3", NodeRole.LEAF) == "eos-leaf"

    def test_override_with_defaults(self):
        binding = RoleBinding(
            defaults={
                NodeRole.SPINE: "sonic-spine",
                NodeRole.LEAF: "sonic-leaf",
                NodeRole.HOST: "linux-netshoot",
            },
            overrides={"host7": NodeOverride(profile="linux-acme", defaults={"mtu": 1500})},
        )
        profile, overrides = binding.profile_and_overrides_for("host7", NodeRole.HOST)
        assert profile == "linux-acme"
        assert overrides == {"mtu": 1500}

    def test_missing_role_raises(self):
        binding = RoleBinding(defaults={NodeRole.SPINE: "sonic-spine"})
        with pytest.raises(KeyError):
            binding.profile_for("leaf1", NodeRole.LEAF)

    def test_from_yaml_dict(self):
        data = {
            "defaults": {"spine": "sonic-spine", "leaf": "sonic-leaf", "host": "linux-netshoot"},
            "overrides": {"leaf3": {"profile": "eos-leaf"}},
        }
        binding = RoleBinding.model_validate(data)
        assert binding.profile_for("leaf3", NodeRole.LEAF) == "eos-leaf"
