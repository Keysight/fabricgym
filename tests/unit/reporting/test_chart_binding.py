"""Chart specs bind through exactly one of source_key / source / role."""

import pytest
from pydantic import ValidationError

from fabricgym._domain.visualization import CdfSpec

pytestmark = pytest.mark.unit


def test_role_binding_is_accepted_and_reported_as_the_binding():
    spec = CdfSpec(title="t", role="p.per_qp_latency", columns=["a"], x_axis="x")
    assert spec.binding == "p.per_qp_latency"


def test_source_binding_is_accepted():
    spec = CdfSpec(title="t", source="v.qp", columns=["a"], x_axis="x")
    assert spec.binding == "v.qp"


def test_plugin_source_key_still_works():
    spec = CdfSpec(title="t", source_key="qp", columns=["a"], x_axis="x")
    assert spec.binding == "qp"


def test_two_bindings_at_once_is_rejected():
    with pytest.raises(ValidationError):
        CdfSpec(title="t", role="p.r", source="v.qp", columns=["a"], x_axis="x")


def test_no_binding_at_all_is_rejected():
    with pytest.raises(ValidationError):
        CdfSpec(title="t", columns=["a"], x_axis="x")


@pytest.mark.parametrize("field_name", ["source_key", "source", "role"])
def test_empty_string_binding_is_rejected(field_name):
    """An empty string must not satisfy "exactly one is set" — it would
    otherwise pass the None-check in the validator while ``binding``'s
    ``or``-chain treats it as falsy, letting the two disagree."""
    with pytest.raises(ValidationError):
        CdfSpec(title="t", **{field_name: ""}, columns=["a"], x_axis="x")


@pytest.mark.parametrize("field_name", ["source_key", "source", "role"])
def test_whitespace_only_binding_is_rejected(field_name):
    """A whitespace-only value is rejected at construction with a clear
    validation error, rather than resolving to a meaningless binding that
    would only fail later as a confusing "no such source" at lookup time."""
    with pytest.raises(ValidationError):
        CdfSpec(title="t", **{field_name: "   "}, columns=["a"], x_axis="x")
