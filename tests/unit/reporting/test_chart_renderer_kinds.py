"""Renderer handlers for the report-config chart kinds."""

import numpy as np
import pandas as pd
import pytest

from fabricgym._domain.visualization import parse_chart_spec
from fabricgym._reporting.render.chart_renderer import ChartRenderError, render_chart

pytestmark = pytest.mark.unit


def line_df():
    return pd.DataFrame(
        {
            "iteration": [1, 2, 3, 1, 2, 3],
            "value": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
            "size": ["128 MB"] * 3 + ["1 GB"] * 3,
            "is_warmup": [True, False, False, True, False, False],
        }
    )


def line_spec(**overrides):
    payload = {
        "kind": "line",
        "title": "t",
        "source_key": "iteration_samples",
        "x": "iteration",
        "y": "value",
    }
    payload.update(overrides)
    return parse_chart_spec(payload)


def test_line_one_trace_per_color_by_value():
    fig = render_chart(line_spec(color_by="size"), line_df())
    scatter_names = [t.name for t in fig.data if t.type == "scatter"]
    assert sorted(scatter_names) == ["1 GB", "128 MB"]


def test_line_single_trace_without_color_by():
    fig = render_chart(line_spec(), line_df())
    assert len([t for t in fig.data if t.type == "scatter"]) == 1


def test_line_color_map_pins_trace_colors():
    fig = render_chart(
        line_spec(color_by="size"), line_df(), color_map={"128 MB": "#111111", "1 GB": "#222222"}
    )
    by_name = {t.name: t for t in fig.data if t.type == "scatter"}
    assert by_name["128 MB"].line.color == "#111111"


def test_where_filter_applies_before_render():
    fig = render_chart(line_spec(color_by="size", where={"size": "1 GB"}), line_df())
    names = [t.name for t in fig.data if t.type == "scatter"]
    assert names == ["1 GB"]


def test_line_hline_and_shade():
    fig = render_chart(
        line_spec(color_by="size", hline=0.0, shade_column="is_warmup", shade_label="warm-up"),
        line_df(),
    )
    assert len(fig.layout.shapes) >= 2  # hline + vrect


def test_line_msg_size_x_format_sets_log_ticks():
    df = pd.DataFrame({"mb": [128.0, 1024.0], "bw": [80.0, 90.0]})
    fig = render_chart(line_spec(x="mb", y="bw", x_format="msg_size"), df)
    assert fig.layout.xaxis.type == "log"
    assert list(fig.layout.xaxis.ticktext) == ["128 MB", "1 GB"]


def test_line_msg_size_x_format_hover_uses_human_units():
    df = pd.DataFrame({"mb": [128.0, 2048.0], "bw": [80.0, 90.0]})
    fig = render_chart(line_spec(x="mb", y="bw", x_format="msg_size"), df)
    trace = fig.data[0]
    assert list(trace.customdata) == ["128 MB", "2 GB"]
    assert "%{customdata}" in trace.hovertemplate
    assert "%{x}" not in trace.hovertemplate


def test_line_missing_column_raises_chart_render_error():
    with pytest.raises(ChartRenderError):
        render_chart(line_spec(y="nope"), line_df())


def test_line_ci_band_adds_band_traces():
    df = pd.DataFrame({"x": [1, 2], "y": [10.0, 11.0], "lo": [9.0, 10.5], "hi": [11.0, 11.5]})
    fig = render_chart(line_spec(x="x", y="y", ci_lower="lo", ci_upper="hi"), df)
    assert len(fig.data) == 3  # band lower, band upper (filled), main line


def test_line_ci_band_uses_group_color():
    df = pd.DataFrame(
        {
            "x": [1, 2, 1, 2],
            "y": [10.0, 11.0, 20.0, 21.0],
            "lo": [9.0, 10.5, 19.0, 20.5],
            "hi": [11.0, 11.5, 21.0, 21.5],
            "grp": ["a", "a", "b", "b"],
        }
    )
    fig = render_chart(
        line_spec(x="x", y="y", ci_lower="lo", ci_upper="hi", color_by="grp"),
        df,
        color_map={"a": "#111111", "b": "#222222"},
    )
    fillcolors = [t.fillcolor for t in fig.data if t.fill == "tonexty"]
    assert fillcolors == ["rgba(17,17,17,0.25)", "rgba(34,34,34,0.25)"]


def test_line_categorical_color_by_orders_traces_by_category():
    df = pd.DataFrame(
        {
            "x": [1, 2, 1, 2],
            "y": [1.0, 2.0, 3.0, 4.0],
            "label": pd.Categorical(
                ["1 GB", "1 GB", "128 MB", "128 MB"],
                categories=["128 MB", "1 GB"],
                ordered=True,
            ),
        }
    )
    fig = render_chart(line_spec(x="x", y="y", color_by="label"), df)
    assert [t.name for t in fig.data] == ["128 MB", "1 GB"]


def test_line_categorical_color_by_emits_no_trace_for_unobserved_category():
    df = pd.DataFrame(
        {
            "x": [1, 2],
            "y": [1.0, 2.0],
            "label": pd.Categorical(["1 GB", "1 GB"], categories=["128 MB", "1 GB"], ordered=True),
        }
    )
    fig = render_chart(line_spec(x="x", y="y", color_by="label"), df)
    assert [t.name for t in fig.data] == ["1 GB"]


def test_line_y_floor_and_ceil_step_round_up_to_next_multiple():
    df = pd.DataFrame({"x": [1, 2, 3], "y": [1.02, 1.08, 1.05]})
    fig = render_chart(line_spec(x="x", y="y", y_floor=1.0, y_ceil_step=1.0), df)
    assert list(fig.layout.yaxis.range) == [1.0, 2.0]


def test_line_y_ceil_step_grows_with_outlier():
    df = pd.DataFrame({"x": [1, 2, 3], "y": [1.02, 2.5, 1.05]})
    fig = render_chart(line_spec(x="x", y="y", y_floor=1.0, y_ceil_step=1.0), df)
    assert list(fig.layout.yaxis.range) == [1.0, 3.0]


def test_line_y_ceil_step_is_strictly_greater_than_max():
    df = pd.DataFrame({"x": [1, 2], "y": [1.5, 2.0]})
    fig = render_chart(line_spec(x="x", y="y", y_floor=1.0, y_ceil_step=1.0), df)
    assert list(fig.layout.yaxis.range) == [1.0, 3.0]


def test_line_y_floor_alone_pins_min_and_autoranges_max():
    df = pd.DataFrame({"x": [1, 2], "y": [1.02, 1.08]})
    fig = render_chart(line_spec(x="x", y="y", y_floor=1.0), df)
    assert fig.layout.yaxis.range[0] == 1.0
    assert fig.layout.yaxis.autorange == "max"


def test_line_y_ceil_step_alone_pins_max_and_autoranges_min():
    df = pd.DataFrame({"x": [1, 2], "y": [1.02, 1.08]})
    fig = render_chart(line_spec(x="x", y="y", y_ceil_step=1.0), df)
    assert fig.layout.yaxis.range[1] == 2.0
    assert fig.layout.yaxis.autorange == "min"


def test_line_y_ceil_step_no_finite_values_keeps_autorange():
    df = pd.DataFrame({"x": [1, 2], "y": [float("nan"), float("nan")]})
    fig = render_chart(line_spec(x="x", y="y", y_floor=1.0, y_ceil_step=1.0), df)
    assert fig.layout.yaxis.range is None


def test_line_fill_zero_ignored_with_multiple_groups():
    fig = render_chart(line_spec(color_by="size", fill_zero=True), line_df())
    assert all(t.fill != "tozeroy" for t in fig.data)


def test_bar_stacked_per_priority():
    df = pd.DataFrame(
        {
            "tier": ["Leaf", "Leaf", "Spine"],
            "pause_frames": [8.0, 2.0, 5.0],
            "priority": ["3", "4", "3"],
        }
    )
    spec = parse_chart_spec(
        {
            "kind": "bar",
            "title": "PFC",
            "source_key": "pfc_totals",
            "x": "tier",
            "y": "pause_frames",
            "color_by": "priority",
            "barmode": "stack",
        }
    )
    fig = render_chart(spec, df)
    assert len(fig.data) == 2  # one bar trace per priority
    assert fig.layout.barmode == "stack"


def bar_spec(**overrides):
    payload = {
        "kind": "bar",
        "title": "t",
        "source_key": "iteration_samples",
        "x": "iteration",
        "y": "value",
    }
    payload.update(overrides)
    return parse_chart_spec(payload)


def test_bar_one_trace_per_color_by_value():
    fig = render_chart(bar_spec(color_by="size"), line_df())
    bar_names = sorted(t.name for t in fig.data if t.type == "bar")
    assert bar_names == ["1 GB", "128 MB"]


def test_bar_rangeslider_enabled_when_set():
    fig = render_chart(bar_spec(rangeslider=True), line_df())
    assert fig.layout.xaxis.rangeslider.visible is True


def test_bar_rangeslider_off_by_default():
    fig = render_chart(bar_spec(), line_df())
    assert fig.layout.xaxis.rangeslider.visible in (None, False)


def test_bar_categorical_color_by_emits_no_future_warning():
    # An ordered-categorical color_by (how size labels arrive from
    # iteration_samples) must group with observed=True so pandas does not
    # raise its observed-default FutureWarning.
    import warnings

    df = line_df().copy()
    df["size"] = pd.Categorical(df["size"], categories=["128 MB", "1 GB"], ordered=True)
    with warnings.catch_warnings():
        warnings.simplefilter("error", FutureWarning)
        fig = render_chart(bar_spec(color_by="size"), df)
    assert len([t for t in fig.data if t.type == "bar"]) == 2


def test_bar_default_single_series_shows_only_first():
    fig = render_chart(bar_spec(color_by="size", default_single_series=True), line_df())
    bars = [t for t in fig.data if t.type == "bar"]
    # groups sort ascending: "1 GB" first, then "128 MB".
    assert bars[0].visible is True
    assert all(t.visible == "legendonly" for t in bars[1:])


def test_bar_default_single_series_off_keeps_all_visible():
    fig = render_chart(bar_spec(color_by="size"), line_df())
    bars = [t for t in fig.data if t.type == "bar"]
    assert all(t.visible in (True, None) for t in bars)


def test_bar_default_single_series_switches_legend_click_semantics():
    # Native fallback config plus the meta sentinel the page script keys off
    # to override single-click to always-isolate / Ctrl+Cmd-click to add.
    fig = render_chart(bar_spec(color_by="size", default_single_series=True), line_df())
    assert fig.layout.legend.itemclick == "toggleothers"
    assert fig.layout.legend.itemdoubleclick == "toggle"
    assert fig.layout.meta == "legendSingleSelect"


def test_bar_without_single_series_keeps_default_legend_clicks():
    fig = render_chart(bar_spec(color_by="size"), line_df())
    assert fig.layout.legend.itemclick is None
    assert fig.layout.legend.itemdoubleclick is None


def test_bar_numeric_x_anchors_first_tick():
    # line_df iteration runs 1..3 -> explicit tick values anchored at the first.
    fig = render_chart(bar_spec(), line_df())
    assert fig.layout.xaxis.tickmode == "array"
    assert fig.layout.xaxis.tickvals[0] == 1.0


def test_bar_numeric_x_first_tick_one_off_then_round_cadence():
    # A filtered start (iteration 11) gets a one-off start tick, then ticks
    # follow the round 10-cadence (20, 30, 40, ...), not 11/20/29/38.
    df = pd.DataFrame({"iteration": list(range(11, 101)), "value": [1.0] * 90})
    fig = render_chart(bar_spec(), df)
    tv = [int(v) for v in fig.layout.xaxis.tickvals]
    assert tv[0] == 11
    assert tv[1:4] == [20, 30, 40]


def test_bar_categorical_x_leaves_ticks_auto():
    df = pd.DataFrame({"tier": ["leaf", "spine"], "value": [1.0, 2.0]})
    fig = render_chart(bar_spec(x="tier", y="value"), df)
    assert fig.layout.xaxis.tickmode is None


def test_table_formats_and_threshold_colors():
    df = pd.DataFrame(
        {
            "fabric": ["clos-4h", "flat-4h"],
            "utilization_pct": [85.0, 42.0],
        }
    )
    spec = parse_chart_spec(
        {
            "kind": "table",
            "title": "Summary",
            "source_key": "fabric_summary",
            "columns": [
                {"col": "fabric", "label": "Fabric"},
                {"col": "utilization_pct", "label": "Utilization (%)", "format": ".1f"},
            ],
            "threshold_styling": {
                "column": "utilization_pct",
                "bands": [
                    {"min": 80, "color": "#e8f5e9"},
                    {"min": 50, "color": "#fff3e0"},
                    {"min": 0, "color": "#ffebee"},
                ],
            },
        }
    )
    fig = render_chart(spec, df)
    table = fig.data[0]
    assert list(table.header.values) == ["<b>Fabric</b>", "<b>Utilization (%)</b>"]
    assert list(table.cells.values[1]) == ["85.0", "42.0"]
    # threshold colors land on the styled column: >=80 green band, <50 red band
    util_colors = list(table.cells.fill.color[1])
    assert util_colors == ["#e8f5e9", "#ffebee"]


def test_table_height_grows_by_one_cell_per_row():
    # A height budgeted wider than the drawn cell leaves the difference as
    # blank space under the last row, which grows with every row added.
    def figure(n_rows):
        df = pd.DataFrame({"run": [f"r{i}" for i in range(n_rows)]})
        spec = parse_chart_spec(
            {
                "kind": "table",
                "title": "Per run",
                "source_key": "runs",
                "columns": [{"col": "run", "label": "Run"}],
            }
        )
        return render_chart(spec, df)

    short, long = figure(30), figure(60)
    cell = long.data[0].cells.height
    assert long.layout.height - short.layout.height == 30 * cell


def test_table_non_numeric_cells_keep_default_fill():
    df = pd.DataFrame({"fabric": ["a"], "utilization_pct": ["—"]})
    spec = parse_chart_spec(
        {
            "kind": "table",
            "title": "Summary",
            "source_key": "fabric_summary",
            "columns": [
                {"col": "fabric", "label": "Fabric"},
                {"col": "utilization_pct", "label": "Utilization (%)"},
            ],
            "threshold_styling": {
                "column": "utilization_pct",
                "bands": [{"min": 0, "color": "#ffebee"}],
            },
        }
    )
    fig = render_chart(spec, df)
    # row index 0 is even → default alternating color is "#f0f4f8"
    # non-numeric "—" cannot be compared to band.min, so threshold is skipped
    assert list(fig.data[0].cells.fill.color[1]) == ["#f0f4f8"]


def test_table_format_applies_to_numpy_scalars_in_object_columns():
    # object-dtype column mixing np.float64 and a placeholder string: the
    # numpy scalar must still honor the format spec, the string passes through
    df = pd.DataFrame(
        {
            "fabric": ["clos-4h", "flat-4h"],
            "utilization_pct": pd.Series([np.float64(85.0), "—"], dtype=object),
        }
    )
    spec = parse_chart_spec(
        {
            "kind": "table",
            "title": "Summary",
            "source_key": "fabric_summary",
            "columns": [
                {"col": "fabric", "label": "Fabric"},
                {"col": "utilization_pct", "label": "Utilization (%)", "format": ".1f"},
            ],
        }
    )
    fig = render_chart(spec, df)
    assert list(fig.data[0].cells.values[1]) == ["85.0", "—"]


def test_cdf_color_by_one_curve_per_group_with_percentile_legend():
    df = pd.DataFrame(
        {
            "fct_s": [0.1, 0.2, 0.3, 0.4, 1.0, 1.1, 1.2, 1.3],
            "fabric": ["a"] * 4 + ["b"] * 4,
        }
    )
    spec = parse_chart_spec(
        {
            "kind": "cdf",
            "title": "FCT",
            "source_key": "fct_samples",
            "columns": ["fct_s"],
            "x_axis": "FCT (seconds)",
            "color_by": "fabric",
            "percentiles": [50, 99],
        }
    )
    fig = render_chart(spec, df)
    lines = [t for t in fig.data if t.mode == "lines"]
    markers = [t for t in fig.data if t.mode == "markers"]
    assert len(lines) == 2
    assert len(markers) == 4  # 2 percentiles x 2 groups
    assert any("P50" in (t.name or "") for t in markers)


def test_cdf_without_new_fields_unchanged():
    df = pd.DataFrame({"v": [1.0, 2.0, 3.0]})
    spec = parse_chart_spec(
        {"kind": "cdf", "title": "t", "source_key": "s", "columns": ["v"], "x_axis": "v"}
    )
    fig = render_chart(spec, df)
    assert len(fig.data) == 1


def heatmap_range_df():
    return pd.DataFrame(
        {
            "Source Rank": [0, 0, 1, 1],
            "Destination Rank": [0, 1, 0, 1],
            "Min latency (ns)": [1.0, 2.0, 3.0, 4.0],
            "Max latency (ns)": [10.0, 20.0, 30.0, 40.0],
        }
    )


def heatmap_spec(**overrides):
    payload = {
        "kind": "heatmap",
        "title": "t",
        "source_key": "trafficgen_qp",
        "row": "Source Rank",
        "col": "Destination Rank",
        "value": "Min latency (ns)",
        "agg": "mean",
    }
    payload.update(overrides)
    return parse_chart_spec(payload)


def test_heatmap_shared_color_range_spans_listed_columns():
    spec = heatmap_spec(value_range_columns=["Min latency (ns)", "Max latency (ns)"])
    fig = render_chart(spec, heatmap_range_df())
    hm = fig.data[0]
    assert hm.zmin == 1.0
    assert hm.zmax == 40.0


def test_heatmap_no_forced_range_by_default():
    fig = render_chart(heatmap_spec(), heatmap_range_df())
    assert fig.data[0].zmin is None
    assert fig.data[0].zmax is None


def test_heatmap_agg_min_and_max_pick_per_cell_extremes():
    # Two QPs share the (0, 0) cell; min/max agg must collapse them to the
    # per-pair extreme rather than the mean.
    df = pd.DataFrame(
        {
            "Source Rank": [0, 0],
            "Destination Rank": [0, 0],
            "Min latency (ns)": [1.0, 5.0],
            "Max latency (ns)": [10.0, 40.0],
        }
    )
    max_fig = render_chart(heatmap_spec(value="Max latency (ns)", agg="max"), df)
    assert max_fig.data[0].z[0][0] == 40.0
    min_fig = render_chart(heatmap_spec(value="Min latency (ns)", agg="min"), df)
    assert min_fig.data[0].z[0][0] == 1.0


def test_heatmap_value_range_columns_missing_raises():
    # A value_range_columns entry absent from the frame fails loudly rather
    # than silently skipping the shared-range computation.
    spec = heatmap_spec(value_range_columns=["Min latency (ns)", "Nonexistent col"])
    with pytest.raises(ChartRenderError):
        render_chart(spec, heatmap_range_df())


def cdf_stat_df():
    return pd.DataFrame({"fct_s": [0.1, 0.2, 0.3, 0.4, 0.5]})


def cdf_stat_spec(**overrides):
    payload = {
        "kind": "cdf",
        "title": "t",
        "source_key": "fct_samples",
        "columns": ["fct_s"],
        "x_axis": "FCT (seconds)",
    }
    payload.update(overrides)
    return parse_chart_spec(payload)


def test_cdf_stat_markers_draw_min_avg_max_lines():
    fig = render_chart(cdf_stat_spec(stat_markers=True), cdf_stat_df())
    shape_xs = sorted(s.x0 for s in fig.layout.shapes)
    assert shape_xs[0] == 0.1  # min
    assert shape_xs[-1] == 0.5  # max
    assert any(abs(x - 0.3) < 1e-9 for x in shape_xs)  # mean
    texts = {a.text for a in fig.layout.annotations}
    assert any(t.startswith("Avg=") for t in texts)


def test_cdf_without_stat_markers_has_no_shapes():
    fig = render_chart(cdf_stat_spec(), cdf_stat_df())
    assert len(fig.layout.shapes) == 0
