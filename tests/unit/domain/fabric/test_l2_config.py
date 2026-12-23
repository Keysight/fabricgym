"""L2Config — fabric-owned L2 intent, authored per cascade tier."""

import pytest
from pydantic import ValidationError

from fabricgym._domain.fabric.spec import L2Config


def test_all_fields_optional_per_tier():
    # A single tier may declare any subset (e.g. nodes: only sets svi_ip).
    L2Config()
    L2Config(svi_ip="192.168.3.1/24")
    L2Config(vlan=3, tagged=True)


def test_svi_ip_requires_cidr():
    with pytest.raises(ValidationError, match="CIDR"):
        L2Config(svi_ip="192.168.3.1")


def test_svi_ip_rejects_garbage():
    with pytest.raises(ValidationError):
        L2Config(svi_ip="not-an-ip/24")


def test_resolved_requires_vlan():
    with pytest.raises(ValueError, match="vlan"):
        L2Config(svi_ip="192.168.3.1/24").resolved()


def test_resolved_fills_defaults():
    r = L2Config(vlan=3).resolved()
    assert r.vlan == 3
    assert r.member_links == "all"
    assert r.tagged is False


def test_resolved_keeps_explicit_values():
    r = L2Config(vlan=3, member_links="host", tagged=True).resolved()
    assert r.member_links == "host"
    assert r.tagged is True


def test_extra_fields_rejected():
    with pytest.raises(ValidationError):
        L2Config(vlan=3, bogus=1)


def test_vlan_range_enforced():
    with pytest.raises(ValidationError):
        L2Config(vlan=0)
    with pytest.raises(ValidationError):
        L2Config(vlan=4095)
    L2Config(vlan=4094)
