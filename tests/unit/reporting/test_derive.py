"""Column derivation: every field a renderer reads, and nothing more."""

from typing import get_args

import pytest

from fabricgym._domain.visualization import (
    BarSpec,
    CdfSpec,
    ChartSpec,
    ExpandableTableSpec,
    GroupedBarSpec,
    HeatmapSpec,
    HighlightSpec,
    LineSpec,
    ScatterSpec,
    TableColumnSpec,
    TableSpec,
    ThresholdBandSpec,
    ThresholdStylingSpec,
)
from fabricgym._reporting.derive import (
    referenced_bindings,
    referenced_columns,
    referenced_columns_by_binding,
)

pytestmark = pytest.mark.unit


def test_cdf_columns_and_color_by():
    spec = CdfSpec(title="t", source_key="s", columns=["a", "b"], x_axis="x", color_by="c")
    assert referenced_columns(spec) == {"a", "b", "c"}


def test_heatmap_includes_value_range_columns():
    spec = HeatmapSpec(
        title="t", source_key="s", row="r", col="c", value="v", value_range_columns=["v", "w"]
    )
    assert referenced_columns(spec) == {"r", "c", "v", "w"}


def test_line_includes_where_keys():
    spec = LineSpec(
        title="t", source_key="s", x="x", y="y", where={"role": "uplink"}, x_axis="x", y_axis="y"
    )
    assert referenced_columns(spec) == {"x", "y", "role"}


def test_scatter_label_template_columns_are_parsed_out_of_braces():
    spec = ScatterSpec(
        title="t",
        source_key="s",
        x="x",
        y="y",
        label_template="rank {Source Rank} -> {Destination Rank}",
    )
    assert referenced_columns(spec) == {"x", "y", "Source Rank", "Destination Rank"}


def test_scatter_label_template_escaped_braces_are_not_columns():
    spec = ScatterSpec(title="t", source_key="s", x="x", y="y", label_template="{{literal}} {col}")
    assert referenced_columns(spec) == {"x", "y", "col"}


def test_scatter_label_template_format_spec_is_stripped():
    spec = ScatterSpec(title="t", source_key="s", x="x", y="y", label_template="{col:.2f}")
    assert referenced_columns(spec) == {"x", "y", "col"}


def test_scatter_label_template_index_access_derives_base_name():
    # format_map(row) splits "col[0]" on "[" and looks up only "row['col']";
    # the index/attribute suffix must not itself be derived as a column.
    spec = ScatterSpec(title="t", source_key="s", x="x", y="y", label_template="{col[0]}")
    assert referenced_columns(spec) == {"x", "y", "col"}


def test_scatter_label_template_attribute_access_derives_base_name():
    spec = ScatterSpec(title="t", source_key="s", x="x", y="y", label_template="{col.attr}")
    assert referenced_columns(spec) == {"x", "y", "col"}


def test_scatter_label_template_with_no_braces_adds_no_columns():
    spec = ScatterSpec(title="t", source_key="s", x="x", y="y", label_template="plain text")
    assert referenced_columns(spec) == {"x", "y"}


def test_scatter_label_template_all_escaped_braces_adds_no_columns():
    spec = ScatterSpec(title="t", source_key="s", x="x", y="y", label_template="{{a}} {{b}}")
    assert referenced_columns(spec) == {"x", "y"}


def test_scatter_without_label_template_only_derives_xy():
    # label_template is None by default; exercises the skip branch.
    spec = ScatterSpec(title="t", source_key="s", x="x", y="y")
    assert referenced_columns(spec) == {"x", "y"}


def test_where_none_and_where_empty_dict_are_equivalent():
    spec_none = CdfSpec(title="t", source_key="s", columns=["a"], x_axis="x", where=None)
    spec_empty = CdfSpec(title="t", source_key="s", columns=["a"], x_axis="x", where={})
    assert referenced_columns(spec_none) == referenced_columns(spec_empty) == {"a"}


def test_blank_optional_column_fields_are_not_derived():
    # The renderer guards these with truthiness (`if spec.color_by:`, etc.),
    # not `is not None` -- none of them reject a blank string, so derivation
    # must agree with the renderer or it would require a column named "".
    spec = LineSpec(
        title="t",
        source_key="s",
        x="x",
        y="y",
        color_by="",
        ci_lower="",
        ci_upper="",
        shade_column="",
    )
    assert referenced_columns(spec) == {"x", "y"}


def test_derivation_does_not_invent_columns():
    spec = CdfSpec(title="t", source_key="s", columns=["a"], x_axis="x")
    assert referenced_columns(spec) == {"a"}


def test_line_includes_ci_and_shade_columns():
    spec = LineSpec(
        title="t",
        source_key="s",
        x="x",
        y="y",
        ci_lower="lo",
        ci_upper="hi",
        shade_column="is_warmup",
    )
    assert referenced_columns(spec) == {"x", "y", "lo", "hi", "is_warmup"}
    # Non-column fields (title, markers, hline, x_format, y_floor, ...) must
    # never leak into the derived set.
    assert "t" not in referenced_columns(spec)


def test_bar_includes_color_by():
    spec = BarSpec(title="t", source_key="s", x="x", y="y", color_by="tier")
    assert referenced_columns(spec) == {"x", "y", "tier"}


def test_grouped_bar_includes_ys():
    spec = GroupedBarSpec(title="t", source_key="s", x="x", ys=["y1", "y2"])
    assert referenced_columns(spec) == {"x", "y1", "y2"}


def test_table_includes_column_col_and_threshold_column():
    spec = TableSpec(
        title="t",
        source_key="s",
        columns=[
            TableColumnSpec(col="a", label="A"),
            TableColumnSpec(col="b", label="B"),
        ],
        threshold_styling=ThresholdStylingSpec(
            column="a", bands=[ThresholdBandSpec(min=0.0, color="#fff")]
        ),
    )
    assert referenced_columns(spec) == {"a", "b"}


def test_table_highlights_derive_their_flag_and_reason_columns():
    spec = TableSpec(
        title="t",
        source_key="s",
        columns=[TableColumnSpec(col="v", label="V")],
        highlights=[HighlightSpec(column="v", flag="v_flag", reason="v_why")],
    )
    assert referenced_columns(spec) == {"v", "v_flag", "v_why"}


def test_a_highlight_must_name_a_shown_column():
    with pytest.raises(ValueError, match="'hidden'"):
        TableSpec(
            title="t",
            source_key="s",
            columns=[TableColumnSpec(col="v", label="V")],
            highlights=[HighlightSpec(column="hidden", flag="f")],
        )


def test_a_column_is_highlighted_at_most_once():
    with pytest.raises(ValueError, match="two highlights"):
        TableSpec(
            title="t",
            source_key="s",
            columns=[TableColumnSpec(col="v", label="V")],
            highlights=[HighlightSpec(column="v", flag="f"), HighlightSpec(column="v", flag="g")],
        )


def test_the_highlight_helper_builds_the_spec():
    from fabricgym import reporting

    assert reporting.highlight("v", "v_flag", "v_why") == HighlightSpec(
        column="v", flag="v_flag", reason="v_why"
    )


def test_expandable_table_columns_and_two_bindings():
    detail = CdfSpec(title="d", source_key="detail_src", columns=["lat"], x_axis="x")
    spec = ExpandableTableSpec(
        title="t",
        source_key="summary_src",
        columns=[TableColumnSpec(col="rank", label="Rank")],
        row_key_column="rank",
        detail=detail,
        detail_filter_column="rank_id",
    )
    assert referenced_columns(spec) == {"rank", "rank_id", "lat"}
    assert referenced_bindings(spec) == ["summary_src", "detail_src"]


def test_non_expandable_specs_have_one_binding():
    spec = CdfSpec(title="t", source_key="s", columns=["a"], x_axis="x")
    assert referenced_bindings(spec) == ["s"]


def test_referenced_columns_raises_for_an_unmatched_spec_kind():
    # A spec that matches none of the eight known cases -- e.g. a ninth
    # union member added without teaching this module about it -- must
    # fail loudly, not silently fall back to only the where-derived
    # columns. Mirrors chart_renderer.render_chart's own case _: raise.
    class _NotARealSpec:
        kind = "bogus"
        where = None
        binding = "fake_binding"

    with pytest.raises(ValueError, match="unhandled chart kind"):
        referenced_columns(_NotARealSpec())  # type: ignore[arg-type]


def test_referenced_columns_by_binding_single_binding_spec_is_one_entry():
    spec = CdfSpec(title="t", source_key="s", columns=["a"], x_axis="x", color_by="c")
    assert referenced_columns_by_binding(spec) == {"s": {"a", "c"}}


def test_referenced_columns_by_binding_splits_expandable_table_by_source():
    # detail_filter_column is a column on the *detail* table (it becomes part
    # of the filter the report layer applies to spec.detail, per
    # _build_expandable_table), not on the summary table -- it must land
    # under the detail binding, not the summary one.
    detail = CdfSpec(title="d", source_key="detail_src", columns=["lat"], x_axis="x")
    spec = ExpandableTableSpec(
        title="t",
        source_key="summary_src",
        columns=[TableColumnSpec(col="rank", label="Rank")],
        row_key_column="rank",
        detail=detail,
        detail_filter_column="rank_id",
    )
    assert referenced_columns_by_binding(spec) == {
        "summary_src": {"rank"},
        "detail_src": {"lat", "rank_id"},
    }


def test_referenced_columns_by_binding_merges_when_bindings_share_a_source():
    detail = CdfSpec(title="d", source_key="same_src", columns=["lat"], x_axis="x")
    spec = ExpandableTableSpec(
        title="t",
        source_key="same_src",
        columns=[TableColumnSpec(col="rank", label="Rank")],
        row_key_column="rank",
        detail=detail,
        detail_filter_column="rank_id",
    )
    # Both bindings name the same source: this is a merge into one entry
    # holding the union, not a collision to raise on.
    assert referenced_columns_by_binding(spec) == {"same_src": {"rank", "lat", "rank_id"}}


def test_expandable_table_outer_where_is_dead_and_not_derived():
    # render_chart refuses ExpandableTableSpec outright (report-internal,
    # rendered by the report layer), and its table builder only ever reads
    # spec.detail.where, never the outer spec.where -- so deriving the
    # outer where's keys would require a column nothing reads.
    detail = CdfSpec(title="d", source_key="detail_src", columns=["lat"], x_axis="x")
    spec = ExpandableTableSpec(
        title="t",
        source_key="summary_src",
        columns=[TableColumnSpec(col="rank", label="Rank")],
        row_key_column="rank",
        detail=detail,
        detail_filter_column="rank_id",
        where={"dead_where_key": "v"},
    )
    assert "dead_where_key" not in referenced_columns(spec)
    assert referenced_columns_by_binding(spec) == {
        "summary_src": {"rank"},
        "detail_src": {"lat", "rank_id"},
    }


def _concrete_spec_classes() -> tuple[type, ...]:
    """Every concrete spec class in the ``ChartSpec`` discriminated union,
    read off the union's own type args rather than a hand-maintained list —
    so a class added to the union is picked up here automatically."""
    union = get_args(ChartSpec)[0]
    return get_args(union)


def _sentinel_instance(cls: type) -> tuple[ChartSpec, set[str]]:
    """Build one instance of ``cls`` with every column-bearing field set to
    a distinct sentinel, and the set of sentinels it should produce."""
    if cls is CdfSpec:
        spec: ChartSpec = CdfSpec(
            title="t",
            source_key="src",
            columns=["sent_columns_0"],
            x_axis="x",
            color_by="sent_color_by",
        )
        return spec, {"sent_columns_0", "sent_color_by"}
    if cls is HeatmapSpec:
        spec = HeatmapSpec(
            title="t",
            source_key="src",
            row="sent_row",
            col="sent_col",
            value="sent_value",
            value_range_columns=["sent_vrc_0", "sent_vrc_1"],
        )
        return spec, {"sent_row", "sent_col", "sent_value", "sent_vrc_0", "sent_vrc_1"}
    if cls is ScatterSpec:
        spec = ScatterSpec(
            title="t",
            source_key="src",
            x="sent_x",
            y="sent_y",
            size="sent_size",
            label_template="{sent_tpl_a} {sent_tpl_b}",
        )
        return spec, {"sent_x", "sent_y", "sent_size", "sent_tpl_a", "sent_tpl_b"}
    if cls is GroupedBarSpec:
        spec = GroupedBarSpec(
            title="t", source_key="src", x="sent_x", ys=["sent_ys_0", "sent_ys_1"]
        )
        return spec, {"sent_x", "sent_ys_0", "sent_ys_1"}
    if cls is LineSpec:
        spec = LineSpec(
            title="t",
            source_key="src",
            x="sent_x",
            y="sent_y",
            color_by="sent_color_by",
            ci_lower="sent_ci_lower",
            ci_upper="sent_ci_upper",
            shade_column="sent_shade",
        )
        return spec, {
            "sent_x",
            "sent_y",
            "sent_color_by",
            "sent_ci_lower",
            "sent_ci_upper",
            "sent_shade",
        }
    if cls is BarSpec:
        spec = BarSpec(
            title="t", source_key="src", x="sent_x", y="sent_y", color_by="sent_color_by"
        )
        return spec, {"sent_x", "sent_y", "sent_color_by"}
    if cls is TableSpec:
        spec = TableSpec(
            title="t",
            source_key="src",
            columns=[
                TableColumnSpec(col="sent_col_0", label="A"),
                TableColumnSpec(col="sent_col_1", label="B"),
            ],
            threshold_styling=ThresholdStylingSpec(
                column="sent_col_0", bands=[ThresholdBandSpec(min=0.0, color="#fff")]
            ),
            highlights=[HighlightSpec(column="sent_col_1", flag="sent_flag", reason="sent_why")],
        )
        return spec, {"sent_col_0", "sent_col_1", "sent_flag", "sent_why"}
    if cls is ExpandableTableSpec:
        detail = CdfSpec(
            title="d", source_key="detail_src", columns=["sent_detail_col"], x_axis="x"
        )
        spec = ExpandableTableSpec(
            title="t",
            source_key="src",
            columns=[TableColumnSpec(col="sent_row_col", label="A")],
            row_key_column="sent_row_key",
            detail=detail,
            detail_filter_column="sent_detail_filter",
        )
        return spec, {
            "sent_row_col",
            "sent_row_key",
            "sent_detail_filter",
            "sent_detail_col",
        }
    raise AssertionError(f"no sentinel factory taught for {cls!r} — teach derive.py and this test")


def test_every_concrete_spec_class_derives_its_sentinel_columns_exactly():
    """Guard against derivation going wrong for fields already classified:
    walks every concrete spec class in the module (discovered from the
    union itself, not a hardcoded list) and asserts derivation returns
    exactly the sentinels planted in its column-bearing fields — no more
    (over-derivation), no less (under-derivation) — for the fields
    ``_sentinel_instance`` already knows about. Also checks that the flat
    union and the per-binding view can never disagree, for every class.

    This test alone cannot catch a *new* column-bearing field on an
    existing class: nothing here forces every field to be accounted for.
    ``test_field_classification_is_total_for_every_concrete_spec_class``
    below is the guard for that."""
    classes = _concrete_spec_classes()
    assert len(classes) == 8, (
        f"expected 8 known concrete spec classes, found {len(classes)}: {classes!r} — "
        "a class was added to or removed from the ChartSpec union; update this test"
    )
    for cls in classes:
        spec, expected = _sentinel_instance(cls)
        assert referenced_columns(spec) == expected, f"{cls.__name__} mismatch"
        by_binding_union: set[str] = set()
        for binding_columns in referenced_columns_by_binding(spec).values():
            by_binding_union |= binding_columns
        assert by_binding_union == expected, (
            f"{cls.__name__}: referenced_columns_by_binding union disagrees with referenced_columns"
        )


# Fields inherited from `_SpecBase`, common to every concrete spec class.
# `where`'s keys are columns (an equality row-filter); the three binding
# fields, `title`, and `kind` are never columns.
_INHERITED_COLUMN_FIELDS = {"where"}
_INHERITED_NON_COLUMN_FIELDS = {"kind", "title", "source_key", "source", "role"}

# Per class, its *own* fields (excluding the ones inherited from
# `_SpecBase` above) split into column-bearing and deliberately-not-column.
# The two sets together, plus the inherited sets above, must equal exactly
# that class's `model_fields` keys — see the totality test below. A field
# in neither set is what the guard exists to catch.
_OWN_FIELD_CLASSIFICATION: dict[type, tuple[set[str], set[str]]] = {
    CdfSpec: (
        {"columns", "color_by"},
        {"x_axis", "x_scale", "x_format", "percentiles", "stat_markers"},
    ),
    HeatmapSpec: (
        {"row", "col", "value", "value_range_columns"},
        {"agg", "colorscale", "value_format", "value_label"},
    ),
    ScatterSpec: ({"x", "y", "size", "label_template"}, set()),
    GroupedBarSpec: ({"x", "ys"}, set()),
    LineSpec: (
        {"x", "y", "color_by", "ci_lower", "ci_upper", "shade_column"},
        {
            "markers",
            "hline",
            "shade_label",
            "x_format",
            "fill_zero",
            "y_floor",
            "y_ceil_step",
            "rangeslider",
            "x_axis",
            "y_axis",
        },
    ),
    BarSpec: (
        {"x", "y", "color_by"},
        {"barmode", "rangeslider", "default_single_series", "x_axis", "y_axis"},
    ),
    TableSpec: ({"columns", "threshold_styling", "highlights"}, set()),
    ExpandableTableSpec: (
        {"columns", "row_key_column", "detail", "detail_filter_column"},
        set(),
    ),
}


def test_field_classification_is_total_for_every_concrete_spec_class():
    """The real exhaustiveness guard: for each concrete spec class, its
    declared column-bearing fields plus its declared non-column fields
    (both above, in ``_OWN_FIELD_CLASSIFICATION``) plus the fields it
    inherits from ``_SpecBase`` must equal exactly ``cls.model_fields``.

    This does not ask the test to independently decide whether a field is
    a column — that judgment belongs to ``derive.py`` alone, and a test
    that re-derived it would just be a second, possibly-wrong
    implementation. It instead asks whether every field has been
    classified as one or the other by a human at all. A newly added field
    lands in neither set and fails this test until someone adds it to one
    — which is what makes the guard total rather than only covering
    fields someone already thought to plant a sentinel in.
    """
    classes = _concrete_spec_classes()
    for cls in classes:
        classification = _OWN_FIELD_CLASSIFICATION.get(cls)
        assert classification is not None, (
            f"no field classification taught for {cls!r} — add an entry to "
            "_OWN_FIELD_CLASSIFICATION"
        )
        column_fields, non_column_fields = classification
        overlap = column_fields & non_column_fields
        assert not overlap, f"{cls.__name__}: fields classified as both: {overlap}"
        classified = (
            column_fields
            | non_column_fields
            | _INHERITED_COLUMN_FIELDS
            | _INHERITED_NON_COLUMN_FIELDS
        )
        actual = set(cls.model_fields)
        unclassified = actual - classified
        assert not unclassified, (
            f"{cls.__name__}: model_fields {unclassified!r} are classified as "
            "neither column-bearing nor non-column here — decide whether "
            "derive.py must read each as a column, teach derive.py if so, "
            "then add it to the appropriate set in _OWN_FIELD_CLASSIFICATION"
        )
        stale = classified - actual
        assert not stale, f"{cls.__name__}: classified fields {stale!r} do not exist on the model"


def test_plotted_value_columns_are_what_each_chart_draws():
    from fabricgym._domain.visualization import (
        BarSpec,
        CdfSpec,
        GroupedBarSpec,
        HeatmapSpec,
        LineSpec,
        ScatterSpec,
        TableColumnSpec,
        TableSpec,
    )
    from fabricgym._reporting.derive import plotted_value_columns

    assert plotted_value_columns(LineSpec(title="t", source_key="s", x="x", y="u")) == ("u",)
    assert plotted_value_columns(ScatterSpec(title="t", source_key="s", x="x", y="u")) == ("u",)
    assert plotted_value_columns(BarSpec(title="t", source_key="s", x="x", y="u")) == ("u",)
    assert plotted_value_columns(
        GroupedBarSpec(title="t", source_key="s", x="x", ys=["a", "b"])
    ) == ("a", "b")
    assert plotted_value_columns(
        CdfSpec(title="t", source_key="s", columns=["a", "b"], x_axis="X")
    ) == ("a", "b")
    assert plotted_value_columns(
        HeatmapSpec(title="t", source_key="s", row="r", col="c", value="v")
    ) == ("v",)
    table = TableSpec(title="t", source_key="s", columns=[TableColumnSpec(col="a", label="A")])
    assert plotted_value_columns(table) == ()
