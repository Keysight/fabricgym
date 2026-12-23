import pytest
from pydantic import ValidationError

from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.platform import AddressingConfig
from fabricgym._infrastructure.fabric.addressing import effective_addressing_source


class TestAddressingSourceAllocate:
    def test_full_block_validates(self):
        cfg = AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/16",
            host_base="10.1.0.0/16",
        )
        assert cfg.source == "allocate"
        assert cfg.fabric_base == "10.0.0.0/16"

    def test_missing_fabric_base_rejected(self):
        with pytest.raises(ValidationError, match="fabric_base"):
            AddressingConfig(source="allocate", host_base="10.1.0.0/16")

    def test_missing_host_base_rejected(self):
        with pytest.raises(ValidationError, match="host_base"):
            AddressingConfig(source="allocate", fabric_base="10.0.0.0/16")


class TestAddressingSourceAdopt:
    def test_no_bases_required(self):
        cfg = AddressingConfig(source="adopt")
        assert cfg.source == "adopt"
        assert cfg.fabric_base is None

    def test_unknown_source_rejected(self):
        with pytest.raises(ValidationError):
            AddressingConfig(source="bogus")


def _bound(source):
    return BoundTopology(
        name="t",
        template="clos",
        params={},
        platform="physical",
        nodes=[],
        links=[],
        addressing_source=source,
    )


class TestEffectiveAddressingSource:
    def test_recorded_source_wins(self):
        assert (
            effective_addressing_source(_bound("none"), AddressingConfig(source="adopt")) == "none"
        )

    def test_unset_falls_back_to_the_platforms(self):
        assert (
            effective_addressing_source(_bound(None), AddressingConfig(source="adopt")) == "adopt"
        )

    def test_recorded_allocate_over_a_pool_less_platform_does_not_raise(self):
        assert (
            effective_addressing_source(_bound("allocate"), AddressingConfig(source="adopt"))
            == "allocate"
        )
