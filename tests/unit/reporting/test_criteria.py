"""Criteria: pass, fail, and unevaluable are three distinct outcomes."""

import pandas as pd
import pytest

from fabricgym._reporting.criteria import (
    Above,
    AtLeast,
    AtMost,
    Below,
    Criterion,
    DuplicateCriterionError,
    Equals,
    FromRole,
    FromSource,
    evaluate_criteria,
)

pytestmark = pytest.mark.unit

RETX = Criterion(
    id="no_retx",
    statement="No retransmitted frames",
    value=FromSource("v.congestion", column="frames_retx", agg="sum"),
    bound=Equals(0),
)


def _resolver(frames_by_run):
    """frames_by_run: {run_label: DataFrame | None}

    The resolver is handed the criterion's ``Value``, not its binding name
    -- a name alone cannot say whether a role or a source is meant.
    """

    def resolve(value, run):
        return frames_by_run[run]

    return resolve


def test_criterion_passes_and_records_the_measured_value():
    res = evaluate_criteria(
        [RETX], ["runA"], resolver=_resolver({"runA": pd.DataFrame({"frames_retx": [0, 0]})})
    )
    assert [r.status for r in res] == ["pass"]
    assert res[0].value == 0


def test_criterion_fails_and_records_the_measured_value():
    res = evaluate_criteria(
        [RETX], ["runA"], resolver=_resolver({"runA": pd.DataFrame({"frames_retx": [3, 4]})})
    )
    assert res[0].status == "fail"
    assert res[0].value == 7


def test_missing_input_is_unevaluable_not_failed():
    res = evaluate_criteria([RETX], ["runA"], resolver=_resolver({"runA": None}))
    assert res[0].status == "unevaluable"
    assert res[0].value is None
    assert "v.congestion" in res[0].reason


def test_missing_column_is_unevaluable_not_failed():
    res = evaluate_criteria(
        [RETX], ["runA"], resolver=_resolver({"runA": pd.DataFrame({"other": [1]})})
    )
    assert res[0].status == "unevaluable"
    assert "frames_retx" in res[0].reason


def test_per_run_criterion_names_the_failing_run():
    frames = {
        "runA": pd.DataFrame({"frames_retx": [0]}),
        "runB": pd.DataFrame({"frames_retx": [5]}),
    }
    res = evaluate_criteria([RETX], ["runA", "runB"], resolver=_resolver(frames))
    failing = [r.run for r in res if r.status == "fail"]
    assert failing == ["runB"]


def test_aggregate_criterion_spans_the_run_set():
    agg = Criterion(
        id="retx_total",
        statement="Total retransmissions bounded",
        value=FromSource("v.congestion", column="frames_retx", agg="sum"),
        bound=AtMost(4),
        per_run=False,
    )
    frames = {
        "runA": pd.DataFrame({"frames_retx": [2]}),
        "runB": pd.DataFrame({"frames_retx": [3]}),
    }
    res = evaluate_criteria([agg], ["runA", "runB"], resolver=_resolver(frames))
    assert len(res) == 1 and res[0].run is None and res[0].status == "fail"


# --- Additional coverage for inputs the brief's own test list sidesteps ---


def test_empty_run_list_per_run_yields_no_results():
    res = evaluate_criteria([RETX], [], resolver=_resolver({}))
    assert res == []


def test_empty_run_list_aggregate_is_unevaluable():
    agg = Criterion(
        id="retx_total",
        statement="Total retransmissions bounded",
        value=FromSource("v.congestion", column="frames_retx", agg="sum"),
        bound=AtMost(4),
        per_run=False,
    )
    res = evaluate_criteria([agg], [], resolver=_resolver({}))
    assert len(res) == 1
    assert res[0].run is None
    assert res[0].status == "unevaluable"
    assert res[0].value is None


def test_zero_row_frame_is_unevaluable_like_missing_data():
    res = evaluate_criteria(
        [RETX], ["runA"], resolver=_resolver({"runA": pd.DataFrame({"frames_retx": []})})
    )
    assert res[0].status == "unevaluable"
    assert res[0].value is None
    assert "v.congestion" in res[0].reason


def test_all_null_column_with_mean_is_unevaluable():
    mean_crit = Criterion(
        id="mean_retx",
        statement="Mean retransmissions bounded",
        value=FromSource("v.congestion", column="frames_retx", agg="mean"),
        bound=AtMost(0),
    )
    res = evaluate_criteria(
        [mean_crit],
        ["runA"],
        resolver=_resolver({"runA": pd.DataFrame({"frames_retx": [None, None]})}),
    )
    assert res[0].status == "unevaluable"
    assert res[0].value is None
    assert "frames_retx" in res[0].reason


def test_all_null_column_with_sum_is_unevaluable_not_a_real_zero():
    # A column that exists but was never populated is unevaluable
    # regardless of `agg` -- `sum([]) == 0` is a convention about empty
    # input, not a measurement, and must not be indistinguishable from a
    # run that genuinely recorded zero retransmissions.
    res = evaluate_criteria(
        [RETX], ["runA"], resolver=_resolver({"runA": pd.DataFrame({"frames_retx": [None, None]})})
    )
    assert res[0].status == "unevaluable"
    assert res[0].value is None
    assert "frames_retx" in res[0].reason


def test_all_null_column_with_count_is_unevaluable():
    count_crit = Criterion(
        id="n_retx_samples",
        statement="At least one sample recorded",
        value=FromSource("v.congestion", column="frames_retx", agg="count"),
        bound=AtLeast(1),
    )
    res = evaluate_criteria(
        [count_crit],
        ["runA"],
        resolver=_resolver({"runA": pd.DataFrame({"frames_retx": [None, None]})}),
    )
    assert res[0].status == "unevaluable"
    assert res[0].value is None
    assert "frames_retx" in res[0].reason


def test_aggregate_all_null_run_makes_the_whole_aggregate_unevaluable():
    # Closes a loophole in the per-run all-or-nothing rule: an all-null
    # run must not be silently skipna'd away by concatenation -- it must
    # be caught the same way a missing frame or column would be, naming
    # the run that was all-null.
    agg = Criterion(
        id="retx_total",
        statement="Total retransmissions bounded",
        value=FromSource("v.congestion", column="frames_retx", agg="sum"),
        bound=AtMost(4),
        per_run=False,
    )
    frames = {
        "runA": pd.DataFrame({"frames_retx": [2]}),
        "runB": pd.DataFrame({"frames_retx": [None, None]}),
    }
    res = evaluate_criteria([agg], ["runA", "runB"], resolver=_resolver(frames))
    assert len(res) == 1
    assert res[0].status == "unevaluable"
    assert res[0].run is None
    assert "runB" in res[0].reason


def test_count_agg_counts_non_null_values():
    count_crit = Criterion(
        id="n_retx_samples",
        statement="At least one sample recorded",
        value=FromSource("v.congestion", column="frames_retx", agg="count"),
        bound=AtLeast(1),
    )
    res = evaluate_criteria(
        [count_crit],
        ["runA"],
        resolver=_resolver({"runA": pd.DataFrame({"frames_retx": [None, 3]})}),
    )
    assert res[0].status == "pass"
    assert res[0].value == 1


def test_per_run_false_missing_on_one_run_is_unevaluable_not_partial():
    agg = Criterion(
        id="retx_total",
        statement="Total retransmissions bounded",
        value=FromSource("v.congestion", column="frames_retx", agg="sum"),
        bound=AtMost(4),
        per_run=False,
    )
    frames = {"runA": pd.DataFrame({"frames_retx": [2]}), "runB": None}
    res = evaluate_criteria([agg], ["runA", "runB"], resolver=_resolver(frames))
    assert len(res) == 1
    assert res[0].status == "unevaluable"
    assert res[0].run is None
    assert "runB" in res[0].reason


def test_below_bound_is_strict_not_inclusive():
    bound = Below(2.0)
    assert bound.statement() == "< 2.0"
    assert bound.satisfied(1.0) is True
    assert bound.satisfied(3.0) is False
    assert bound.satisfied(2.0) is False  # the boundary itself does not satisfy a strict bound


def test_above_bound_is_strict_not_inclusive():
    bound = Above(0.5)
    assert bound.statement() == "> 0.5"
    assert bound.satisfied(1.0) is True
    assert bound.satisfied(0.0) is False
    assert bound.satisfied(0.5) is False  # the boundary itself does not satisfy a strict bound


def test_every_bound_statement_renders_the_text_a_report_would_print():
    assert Equals(0).statement() == "= 0"
    assert AtMost(4).statement() == "<= 4"
    assert AtLeast(1).statement() == ">= 1"
    assert Below(2.0).statement() == "< 2.0"
    assert Above(0.5).statement() == "> 0.5"


def test_non_numeric_column_is_unevaluable_not_raising():
    res = evaluate_criteria(
        [RETX], ["runA"], resolver=_resolver({"runA": pd.DataFrame({"frames_retx": ["a", "b"]})})
    )
    assert res[0].status == "unevaluable"
    assert res[0].value is None
    assert "frames_retx" in res[0].reason


def test_a_raising_resolver_does_not_destroy_other_criteria():
    def flaky_resolver(value, run):
        if value.binding == "v.broken":
            raise RuntimeError("boom")
        return pd.DataFrame({"frames_retx": [0]})

    broken = Criterion(
        id="broken",
        statement="A criterion whose source is broken",
        value=FromSource("v.broken", column="x", agg="sum"),
        bound=Equals(0),
    )
    res = evaluate_criteria([RETX, broken], ["runA"], resolver=flaky_resolver)
    by_id = {r.id: r for r in res}
    assert by_id["no_retx"].status == "pass"
    assert by_id["broken"].status == "unevaluable"
    assert by_id["broken"].value is None


def test_empty_criteria_list_yields_no_results():
    res = evaluate_criteria([], ["runA"], resolver=_resolver({"runA": None}))
    assert res == []


def test_duplicate_criterion_ids_raise():
    duplicate = Criterion(
        id="no_retx",
        statement="A different statement, same id",
        value=FromSource("v.congestion", column="frames_retx", agg="sum"),
        bound=AtMost(0),
    )
    with pytest.raises(DuplicateCriterionError):
        evaluate_criteria([RETX, duplicate], ["runA"], resolver=_resolver({"runA": None}))


def test_two_criteria_on_one_name_with_different_kinds_get_their_own_frames():
    """The case the old ``resolver(binding, run)`` signature could not
    express at all.

    A source and a role are explicitly allowed to share a stem, so a report
    may hold a ``FromRole`` and a ``FromSource`` on one name. Handed only
    that name, a resolver had to serve both from one frame -- reporting a
    number computed from the wrong table as a verdict. Receiving the
    ``Value`` makes each criterion's kind part of the call, so this is now
    structurally impossible rather than merely unlikely.
    """

    def resolve(value, run):
        return pd.DataFrame({"v": [1.0 if isinstance(value, FromRole) else 1000.0]})

    from_role = Criterion(
        id="role-side",
        statement="the role's value is small",
        value=FromRole("dual", column="v", agg="max"),
        bound=AtMost(10.0),
    )
    from_source = Criterion(
        id="source-side",
        statement="the source's value is large",
        value=FromSource("dual", column="v", agg="max"),
        bound=AtLeast(100.0),
    )
    res = evaluate_criteria([from_role, from_source], ["runA"], resolver=resolve)
    assert [(r.id, r.status, r.value) for r in res] == [
        ("role-side", "pass", 1.0),
        ("source-side", "pass", 1000.0),
    ]
