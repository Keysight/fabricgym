import pytest

from fabricgym._domain.impairments.registry import ImpairmentRegistry
from tests.impairment_fakes import fake_definition

pytestmark = pytest.mark.unit


def test_register_and_get_by_short_and_qualified_name() -> None:
    reg = ImpairmentRegistry()
    d = fake_definition()
    reg.register(d)
    assert reg.get("fake") is d
    assert reg.get("tests.fake") is d


def test_duplicate_registration_rejected() -> None:
    reg = ImpairmentRegistry()
    reg.register(fake_definition())
    with pytest.raises(ValueError, match="already registered"):
        reg.register(fake_definition())


def test_unknown_kind() -> None:
    with pytest.raises(KeyError, match="no impairment kind 'nope'"):
        ImpairmentRegistry().get("nope")


def test_workload_definition_event_fidelity_defaults_empty() -> None:
    from fabricgym._domain.workloads.registry import default_registry
    from fabricgym._infrastructure.workloads.callback import (
        QUALIFIED_NAME,
        register_callback_definition,
    )

    register_callback_definition()
    assert default_registry.get(QUALIFIED_NAME).event_fidelity == {}
