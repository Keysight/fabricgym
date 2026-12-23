"""table_cells(): a TableSpec's cells as text, fill and highlight, for either renderer."""

import pandas as pd
import pytest

from fabricgym._domain.visualization import (
    HighlightSpec,
    TableColumnSpec,
    TableSpec,
    ThresholdBandSpec,
    ThresholdStylingSpec,
)
from fabricgym._reporting.render.chart_renderer import ChartRenderError, render_chart
from fabricgym._reporting.render.table_cells import table_cells

pytestmark = pytest.mark.unit


def _spec(**overrides):
    fields = {
        "title": "t",
        "source_key": "s",
        "columns": [
            TableColumnSpec(col="run", label="Run"),
            TableColumnSpec(col="v", label="V", format=".2f"),
        ],
    }
    fields.update(overrides)
    return TableSpec(**fields)


def _frame(**extra):
    return pd.DataFrame({"run": ["a", "b", "c"], "v": [1.0, 2.5, None], **extra})


def test_cells_are_formatted_like_the_plotly_table():
    cells = table_cells(_spec(), _frame())
    assert cells.labels == ["Run", "V"]
    assert [[c.text for c in row] for row in cells.rows] == [
        ["a", "1.00"],
        ["b", "2.50"],
        ["c", "—"],
    ]
    table = render_chart(_spec(), _frame()).data[0]
    assert [list(col) for col in table.cells.values] == [["a", "b", "c"], ["1.00", "2.50", "—"]]


def test_threshold_fills_land_on_the_styled_column_only():
    spec = _spec(
        threshold_styling=ThresholdStylingSpec(
            column="v",
            bands=[ThresholdBandSpec(min=2, color="#0f0"), ThresholdBandSpec(min=0, color="#f00")],
        )
    )
    cells = table_cells(spec, _frame())
    assert [row[1].fill for row in cells.rows] == ["#f00", "#0f0", None]
    assert all(row[0].fill is None for row in cells.rows)


def test_only_flagged_cells_are_highlighted_with_their_reason():
    spec = _spec(highlights=[HighlightSpec(column="v", flag="hot", reason="why")])
    frame = _frame(hot=[False, True, False], why=["", "above the range", ""])
    cells = table_cells(spec, frame)
    assert [row[1].flagged for row in cells.rows] == [False, True, False]
    assert cells.rows[1][1].reason == "above the range"
    assert not any(row[0].flagged for row in cells.rows)
    assert cells.flagged_rows() == [1]
    assert cells.reasons(1) == ["above the range"]


def test_missing_values_in_a_flag_column_are_not_flags():
    """A run-set frame concatenated from runs that did and did not compute a
    flag carries None, NaN and pd.NA side by side in an object column."""
    spec = _spec(highlights=[HighlightSpec(column="v", flag="hot", reason="why")])
    frame = _frame(
        hot=pd.Series([None, float("nan"), pd.NA], dtype=object),
        why=pd.Series([None, float("nan"), pd.NA], dtype=object),
    )
    cells = table_cells(spec, frame)
    assert cells.flagged_rows() == []
    assert all(row[1].reason == "" for row in cells.rows)


def test_a_highlight_whose_flag_column_is_missing_is_a_render_error():
    spec = _spec(highlights=[HighlightSpec(column="v", flag="hot")])
    with pytest.raises(ChartRenderError, match="hot"):
        table_cells(spec, _frame())


def test_where_filters_rows_first():
    cells = table_cells(_spec(where={"run": "b"}), _frame())
    assert [[c.text for c in row] for row in cells.rows] == [["b", "2.50"]]


def test_two_highlights_on_one_row_give_both_reasons_in_column_order():
    spec = _spec(
        highlights=[
            HighlightSpec(column="v", flag="f2", reason="r2"),
            HighlightSpec(column="run", flag="f1", reason="r1"),
        ]
    )
    frame = _frame(f1=[True, False, False], r1=["odd run", "", ""], f2=[True, False, False])
    frame["r2"] = ["odd value", "", ""]
    assert table_cells(spec, frame).reasons(0) == ["odd run", "odd value"]
