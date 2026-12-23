import pytest

from fabricgym._application.template_resolver import TemplateResolver
from fabricgym._domain.fabric.errors import TemplateResolutionError


class TestTemplateResolver:
    def test_resolve_build_time_vars(self):
        resolver = TemplateResolver()
        result = resolver.resolve_build_time(
            "ip link set {interface} mtu {mtu}",
            {"interface": "eth1", "mtu": 9000},
        )
        assert result == "ip link set eth1 mtu 9000"

    def test_deploy_time_vars_preserved(self):
        resolver = TemplateResolver()
        result = resolver.resolve_build_time(
            "ip addr add {ip}/{prefix_len} dev {interface}",
            {"interface": "eth1"},
        )
        assert result == "ip addr add {ip}/{prefix_len} dev eth1"

    def test_escaped_braces_preserved(self):
        resolver = TemplateResolver()
        result = resolver.resolve_build_time(
            'echo "{{"hello": "{node_name}"}}"',
            {"node_name": "spine1"},
        )
        assert '{"hello": "spine1"}' in result

    def test_unknown_variable_raises(self):
        resolver = TemplateResolver()
        with pytest.raises(TemplateResolutionError, match="typo_var"):
            resolver.resolve_build_time(
                "set {interface} {typo_var}",
                {"interface": "eth1"},
            )

    def test_validate_only_deploy_vars_remain(self):
        resolver = TemplateResolver()
        resolver.validate_unresolved("ip addr add {ip}/{prefix_len} dev eth1")

    def test_validate_catches_build_time_var(self):
        resolver = TemplateResolver()
        with pytest.raises(TemplateResolutionError, match="mtu"):
            resolver.validate_unresolved("ip link set eth1 mtu {mtu}")

    def test_resolve_deploy_time_vars(self):
        resolver = TemplateResolver()
        result = resolver.resolve_deploy_time(
            "ip addr add {ip}/{prefix_len} dev eth1",
            {"ip": "10.0.0.1", "prefix_len": 31},
        )
        assert result == "ip addr add 10.0.0.1/31 dev eth1"
