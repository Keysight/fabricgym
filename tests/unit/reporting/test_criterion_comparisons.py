"""Criteria written as comparisons: `PFC_TOTALS.pause_frames.sum() <= 0.0`."""

import dataclasses

import pytest

from fabricgym._reporting.criteria import (
    Above,
    Aggregate,
    AtLeast,
    AtMost,
    Below,
    Comparison,
    Criterion,
    Equals,
    FromRole,
    FromSource,
)

pytestmark = pytest.mark.unit

VALUE = FromSource(source="s", column="c", agg="min")
AGG = Aggregate(VALUE)


@pytest.mark.parametrize(
    ("comparison", "bound"),
    [
        (AGG >= 5, AtLeast(5)),
        (AGG > 0.0, Above(0.0)),
        (AGG <= 2, AtMost(2)),
        (AGG < 10.0, Below(10.0)),
        (5 <= AGG, AtLeast(5)),
        (10.0 > AGG, Below(10.0)),
    ],
)
def test_each_operator_builds_its_bound(comparison, bound):
    assert comparison == Comparison(value=VALUE, bound=bound)


def test_the_bound_keeps_the_number_as_written():
    assert (AGG > 0.0).bound.statement() == "> 0.0"
    assert (AGG > 0).bound.statement() == "> 0"


def test_a_comparison_has_no_truth_value():
    with pytest.raises(TypeError, match="evaluated later"):
        bool(AGG >= 5)


def test_a_chained_comparison_fails_loudly():
    with pytest.raises(TypeError, match="evaluated later"):
        0 < AGG < 10  # noqa: B015


def test_an_aggregate_has_no_truth_value():
    with pytest.raises(TypeError, match="evaluated later"):
        bool(AGG)


@pytest.mark.parametrize("other", ["5", True, None, [5]])
def test_comparing_against_a_non_number_raises(other):
    with pytest.raises(TypeError):
        AGG >= other  # noqa: B015


def test_criterion_takes_a_comparison():
    criterion = Criterion("c", "statement", AGG >= 3)
    assert (criterion.value, criterion.bound) == (VALUE, AtLeast(3))
    assert criterion.per_run is True


def test_criterion_keeps_the_low_level_form():
    role_value = FromRole(role="r", column="v", agg="max")
    criterion = Criterion(id="c", statement="s", value=role_value, bound=Equals(0), per_run=False)
    assert (criterion.value, criterion.bound, criterion.per_run) == (role_value, Equals(0), False)


def test_criterion_survives_dataclasses_replace():
    criterion = Criterion("c", "statement", AGG >= 3)
    assert dataclasses.replace(criterion, per_run=False).per_run is False


def test_equality_is_rejected_with_the_supported_operators_named():
    with pytest.raises(TypeError, match="<, <=, > and >="):
        Criterion("c", "statement", AGG == 0)


def test_both_forms_at_once_is_rejected():
    with pytest.raises(TypeError, match="not both"):
        Criterion("c", "statement", AGG >= 3, value=VALUE, bound=AtLeast(3))


def test_neither_form_is_rejected():
    with pytest.raises(TypeError, match="both value= and bound="):
        Criterion("c", "statement", value=VALUE)
