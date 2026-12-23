"""HostBinding: the four legal site host-entry forms and their rejections."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from fabricgym._domain.fabric.site import HostBinding, is_ip_literal


class TestIsIpLiteral:
    def test_v4_and_v6_literals(self):
        assert is_ip_literal("192.0.2.10")
        assert is_ip_literal("2001:db8::1")

    def test_names_are_not_literals(self):
        assert not is_ip_literal("leaf-a.example.com")
        assert not is_ip_literal("leaf-a")


class TestHostBinding:
    def test_name_and_ip(self):
        hb = HostBinding(name="leaf-a.example.com", ip="192.0.2.10")
        assert hb.host == "leaf-a.example.com"
        assert hb.control_address == "192.0.2.10"

    def test_name_only(self):
        hb = HostBinding(name="leaf-a.example.com")
        assert hb.host == "leaf-a.example.com"
        assert hb.control_address is None

    def test_ip_only(self):
        hb = HostBinding(ip="192.0.2.10")
        assert hb.host == "192.0.2.10"
        assert hb.control_address is None  # dialing host directly, as today

    def test_v6_ip_accepted(self):
        assert HostBinding(ip="2001:db8::1").host == "2001:db8::1"

    def test_empty_mapping_rejected(self):
        with pytest.raises(ValidationError, match="at least one"):
            HostBinding()

    def test_ip_literal_name_rejected(self):
        with pytest.raises(ValidationError, match="hostname"):
            HostBinding(name="192.0.2.10")

    def test_non_literal_ip_rejected(self):
        with pytest.raises(ValidationError, match="IP literal"):
            HostBinding(ip="leaf-a.example.com")

    def test_extra_keys_rejected(self):
        with pytest.raises(ValidationError):
            HostBinding.model_validate({"name": "leaf-a", "mgmt": "x"})

    def test_empty_name_rejected(self):
        with pytest.raises(ValidationError, match="non-empty hostname"):
            HostBinding(name="")

    def test_whitespace_only_name_rejected(self):
        with pytest.raises(ValidationError, match="non-empty hostname"):
            HostBinding(name="  ")

    def test_empty_ip_rejected(self):
        with pytest.raises(ValidationError, match="non-empty IP literal"):
            HostBinding(ip="")


class TestOf:
    def test_plain_name_string(self):
        hb = HostBinding.of("leaf-a.example.com")
        assert hb.name == "leaf-a.example.com" and hb.ip is None

    def test_plain_ip_string(self):
        hb = HostBinding.of("192.0.2.10")
        assert hb.ip == "192.0.2.10" and hb.name is None

    def test_passthrough(self):
        hb = HostBinding(name="leaf-a")
        assert HostBinding.of(hb) is hb

    def test_empty_string_rejected(self):
        with pytest.raises(ValidationError, match="non-empty hostname"):
            HostBinding.of("")
