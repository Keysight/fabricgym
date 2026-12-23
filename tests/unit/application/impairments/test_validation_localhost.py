"""Impairments are refused on the built-in localhost topology."""

import pytest

from fabricgym._application.impairments.validation import (
    ImpairmentValidationError,
    validate_impairments,
)
from fabricgym._domain.fabric.builtin import localhost_topology
from fabricgym._domain.impairments.registry import ImpairmentRegistry
from fabricgym._domain.impairments.spec import ImpairmentSpec
from tests.impairment_fakes import fake_definition

pytestmark = pytest.mark.unit


def test_impairments_on_localhost_are_refused():
    reg = ImpairmentRegistry()
    reg.register(fake_definition(actuation=0.001))
    spec = ImpairmentSpec(
        name="a",
        kind="fake",
        target={"id": "a"},
        trigger={"anchor": {"kind": "trial_start"}, "tolerance": 0.01},
    )
    with pytest.raises(ImpairmentValidationError) as exc:
        validate_impairments(
            [spec],
            topology=localhost_topology(),
            registry=reg,
            event_fidelity={},
            callback_run=True,
        )
    assert exc.value.errors == [
        "impairment 'a': impairments need a topology in a lab; localhost is for smoke runs"
    ]
