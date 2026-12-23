"""Scope comes from where a requirement is placed; `Chart` replaces `ChartEntry`."""

import pytest

from fabricgym._domain.visualization import CdfSpec, ExpandableTableSpec, LineSpec, TableColumnSpec
from fabricgym._reporting.authoring import any_run, requirement, requires_tiers
from fabricgym._reporting.handles import source_handle
from fabricgym._reporting.report import (
    DEFAULT_PLACEHOLDER,
    Chart,
    PlacementConflictError,
    Report,
    Section,
    column,
)
from fabricgym._reporting.requirements import Outcome, custom

pytestmark = pytest.mark.unit


@requirement("always")
def ALWAYS(run):
    return None


def _line(source="test.placement.src"):
    return LineSpec(title="The Title", source=source, x="x", y="y")


def test_placement_fills_scope_at_each_level():
    chart = Chart("c", _line(), requires=[ALWAYS])
    section = Section("s", "S", requires=[ALWAYS], charts=[chart])
    report = Report("r", "R", requires=[ALWAYS], sections=[section])
    assert report.requires[0].scope == "report"
    assert section.requires[0].scope == "section"
    assert chart.requires[0].scope == "chart"


def test_one_requirement_placed_twice_gets_two_independent_scopes():
    chart = Chart("c", _line(), requires=[ALWAYS])
    section = Section("s", "S", requires=[ALWAYS], charts=[chart])
    assert (section.requires[0].scope, chart.requires[0].scope) == ("section", "chart")
    assert ALWAYS.scope is None


def test_any_run_survives_placement():
    section = Section("s", "S", requires=[any_run(requires_tiers(2))])
    assert (section.requires[0].scope, section.requires[0].quantifier) == ("section", "any")


def test_an_explicit_matching_scope_is_kept():
    explicit = custom(
        "e", lambda loader: Outcome("satisfied"), scope="per_run", unknown="unmet", kind="run"
    )
    assert Chart("c", _line(), requires=[explicit]).requires[0].scope == "per_run"


def test_a_conflicting_explicit_scope_raises():
    explicit = custom(
        "e", lambda loader: Outcome("satisfied"), scope="report", unknown="unmet", kind="run"
    )
    with pytest.raises(PlacementConflictError, match="chart 'c'.*'e'.*'report'"):
        Chart("c", _line(), requires=[explicit])


def test_the_heading_is_the_chart_title():
    assert Chart("c", _line()).heading == "The Title"


def test_sections_are_per_fabric_by_default():
    assert Section("s", "S").per_fabric is True


def test_placeholder_prefers_the_chart_then_the_handle_then_the_default():
    handle = source_handle("test.placement.empty", ["x", "y"], empty="Handle text.")
    assert Chart("c", _line(handle), placeholder="Chart text.").placeholder_for(handle) == (
        "Chart text."
    )
    assert Chart("c", _line(handle)).placeholder_for(handle) == "Handle text."
    assert Chart("c", _line("test.placement.bare")).placeholder_for("test.placement.bare") == (
        DEFAULT_PLACEHOLDER
    )


def test_an_expandable_table_resolves_each_binding_separately():
    summary = source_handle("test.placement.summary", ["k"])
    detail = source_handle("test.placement.detail", ["k", "v"], empty="No detail.")
    spec = ExpandableTableSpec(
        title="T",
        source=summary,
        row_key_column="k",
        detail_filter_column="k",
        columns=[TableColumnSpec(col="k", label="K")],
        detail=CdfSpec(title="D", source=detail, columns=["v"], x_axis="v"),
    )
    chart = Chart("t", spec)
    assert chart.placeholder_for(summary) == DEFAULT_PLACEHOLDER
    assert chart.placeholder_for(detail) == "No detail."


def test_column_builds_a_table_column():
    assert column("a", "A", ".2f") == TableColumnSpec(col="a", label="A", format=".2f")
    assert column("a") == TableColumnSpec(col="a", label="a")
