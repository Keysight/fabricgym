"""Tests for the generic ChartSpec renderer."""

from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import pytest

from fabricgym._domain.visualization import CdfSpec, GroupedBarSpec, HeatmapSpec, ScatterSpec
from fabricgym._reporting.render.chart_renderer import render_chart


def test_render_chart_dispatches_on_kind() -> None:
    spec = CdfSpec(title="t", source_key="qp", columns=["x"], x_axis="x")
    df = pd.DataFrame({"x": [1.0, 2.0, 3.0]})
    fig = render_chart(spec, df)
    assert isinstance(fig, go.Figure)


def test_cdf_renders_one_trace_per_column() -> None:
    spec = CdfSpec(
        title="Latency CDF",
        source_key="qp",
        columns=["min", "avg", "max"],
        x_axis="Latency (ns)",
        x_scale="log",
    )
    df = pd.DataFrame(
        {
            "min": [10, 20, 30, 40],
            "avg": [15, 25, 35, 45],
            "max": [50, 60, 70, 80],
        }
    )

    fig = render_chart(spec, df)
    assert len(fig.data) == 3
    assert {t.name for t in fig.data} == {"min", "avg", "max"}


def test_cdf_uses_log_scale_when_requested() -> None:
    spec = CdfSpec(title="t", source_key="qp", columns=["x"], x_axis="x", x_scale="log")
    fig = render_chart(spec, pd.DataFrame({"x": [1, 2, 3]}))
    assert fig.layout.xaxis.type == "log"
    # Power-of-ten tick labels (10^3), not SI suffixes (k, M) that read as units.
    assert fig.layout.xaxis.exponentformat == "power"


def test_cdf_linear_scale_keeps_default_tick_format() -> None:
    spec = CdfSpec(title="t", source_key="qp", columns=["x"], x_axis="x")
    fig = render_chart(spec, pd.DataFrame({"x": [1, 2, 3]}))
    assert fig.layout.xaxis.exponentformat is None


def test_cdf_duration_ns_renders_unit_scaled_decade_ticks() -> None:
    spec = CdfSpec(
        title="t",
        source_key="qp",
        columns=["min", "max"],
        x_axis="Latency",
        x_scale="log",
        x_format="duration_ns",
    )
    # Data spans 800 ns .. 2.5 ms: decades 10^2 .. 10^7.
    df = pd.DataFrame({"min": [800.0, 1200.0], "max": [90_000.0, 2_500_000.0]})
    fig = render_chart(spec, df)
    assert list(fig.layout.xaxis.tickvals) == [1e2, 1e3, 1e4, 1e5, 1e6, 1e7]
    assert list(fig.layout.xaxis.ticktext) == [
        "100 ns",
        "1 µs",
        "10 µs",
        "100 µs",
        "1 ms",
        "10 ms",
    ]


def test_cdf_duration_ns_with_empty_data_keeps_power_format() -> None:
    spec = CdfSpec(
        title="t",
        source_key="qp",
        columns=["x"],
        x_axis="Latency",
        x_scale="log",
        x_format="duration_ns",
    )
    fig = render_chart(spec, pd.DataFrame({"x": [float("nan")]}))
    assert fig.layout.xaxis.tickvals is None
    assert fig.layout.xaxis.exponentformat == "power"


@pytest.mark.parametrize(
    ("ns", "label"),
    [
        (1.0, "1 ns"),
        (999.0, "999 ns"),
        (1e3, "1 µs"),
        (2.5e4, "25 µs"),
        (1e6, "1 ms"),
        (1e9, "1 s"),
        (3e10, "30 s"),
    ],
)
def test_format_duration_ns(ns: float, label: str) -> None:
    from fabricgym._reporting.render.core.formatting import format_duration_ns

    assert format_duration_ns(ns) == label


def test_cdf_y_values_in_unit_interval() -> None:
    spec = CdfSpec(title="t", source_key="qp", columns=["x"], x_axis="x")
    fig = render_chart(spec, pd.DataFrame({"x": [3, 1, 2]}))
    ys = fig.data[0].y
    assert min(ys) > 0 and max(ys) <= 1.0


def test_cdf_raises_when_column_missing() -> None:
    spec = CdfSpec(title="t", source_key="qp", columns=["missing_col"], x_axis="x")
    with pytest.raises(Exception, match="missing_col"):
        render_chart(spec, pd.DataFrame({"x": [1]}))


def test_heatmap_pivots_on_row_and_col() -> None:
    spec = HeatmapSpec(
        title="Retx",
        source_key="qp",
        row="Source Rank",
        col="Destination Rank",
        value="Frames ReTx",
        agg="sum",
    )
    df = pd.DataFrame(
        [
            {"Source Rank": 0, "Destination Rank": 1, "Frames ReTx": 3},
            {"Source Rank": 0, "Destination Rank": 1, "Frames ReTx": 2},  # sum -> 5
            {"Source Rank": 1, "Destination Rank": 0, "Frames ReTx": 0},
        ]
    )

    fig = render_chart(spec, df)
    assert len(fig.data) == 1
    assert fig.data[0].type == "heatmap"
    # z is a 2D array; verify the (0,1) cell summed
    z = fig.data[0].z
    assert z[0][1] == 5


def test_heatmap_uses_mean_when_requested() -> None:
    spec = HeatmapSpec(title="t", source_key="qp", row="a", col="b", value="v", agg="mean")
    df = pd.DataFrame(
        [
            {"a": 0, "b": 0, "v": 10},
            {"a": 0, "b": 0, "v": 30},  # mean -> 20
        ]
    )
    fig = render_chart(spec, df)
    assert fig.data[0].z[0][0] == 20


def test_heatmap_raises_when_column_missing() -> None:
    spec = HeatmapSpec(title="t", source_key="qp", row="a", col="b", value="v")
    with pytest.raises(Exception, match="'v'"):
        render_chart(spec, pd.DataFrame({"a": [1], "b": [2]}))  # no "v"


def test_heatmap_duration_ns_renders_unit_scaled_colorbar_ticks() -> None:
    spec = HeatmapSpec(
        title="Latency",
        source_key="qp",
        row="Source Rank",
        col="Destination Rank",
        value="Min latency (ns)",
        agg="min",
        value_range_columns=["Min latency (ns)", "Max latency (ns)"],
        value_format="duration_ns",
        value_label="Min latency",
    )
    df = pd.DataFrame(
        [
            {
                "Source Rank": 0,
                "Destination Rank": 1,
                "Min latency (ns)": 800.0,
                "Max latency (ns)": 1350.0,
            },
            {
                "Source Rank": 1,
                "Destination Rank": 0,
                "Min latency (ns)": 950.0,
                "Max latency (ns)": 1200.0,
            },
        ]
    )
    fig = render_chart(spec, df)
    cb = fig.data[0].colorbar
    assert cb.title.text == "Min latency"
    # Shared color range 800..1350 ns -> 100 ns steps, labeled in ns then µs.
    assert list(cb.tickvals) == [800.0, 900.0, 1000.0, 1100.0, 1200.0, 1300.0]
    assert list(cb.ticktext) == ["800 ns", "900 ns", "1 µs", "1.1 µs", "1.2 µs", "1.3 µs"]


def test_heatmap_plain_format_keeps_default_colorbar() -> None:
    spec = HeatmapSpec(title="t", source_key="qp", row="a", col="b", value="v")
    fig = render_chart(spec, pd.DataFrame([{"a": 0, "b": 0, "v": 10}]))
    cb = fig.data[0].colorbar
    assert cb.title.text == "v"
    assert cb.tickvals is None


def test_scatter_renders_with_size_and_label() -> None:
    spec = ScatterSpec(
        title="CNP/NACK",
        source_key="qp",
        x="CNP Tx",
        y="NACK Rx",
        size="ECN CE Rx",
        label_template="rank {Source Rank} → {Destination Rank}",
    )
    df = pd.DataFrame(
        [
            {"Source Rank": 0, "Destination Rank": 1, "CNP Tx": 100, "NACK Rx": 5, "ECN CE Rx": 50},
            {
                "Source Rank": 0,
                "Destination Rank": 2,
                "CNP Tx": 200,
                "NACK Rx": 10,
                "ECN CE Rx": 80,
            },
        ]
    )

    fig = render_chart(spec, df)
    assert len(fig.data) == 1
    assert fig.data[0].type == "scatter"
    assert list(fig.data[0].x) == [100, 200]
    assert list(fig.data[0].text) == ["rank 0 → 1", "rank 0 → 2"]


def test_scatter_without_size_or_label() -> None:
    spec = ScatterSpec(title="t", source_key="qp", x="x", y="y")
    df = pd.DataFrame({"x": [1, 2], "y": [3, 4]})
    fig = render_chart(spec, df)
    assert len(fig.data) == 1


def test_scatter_label_template_missing_column_raises_chart_render_error() -> None:
    """A label_template referencing a column not in the source should produce a
    ChartRenderError, not a bare KeyError — callers handle one exception type."""
    from fabricgym._reporting.render.chart_renderer import ChartRenderError

    spec = ScatterSpec(
        title="t",
        source_key="qp",
        x="x",
        y="y",
        label_template="{nope}",
    )
    df = pd.DataFrame({"x": [1], "y": [2]})

    with pytest.raises(ChartRenderError, match="nope"):
        render_chart(spec, df)


def test_grouped_bar_renders_one_trace_per_y() -> None:
    spec = GroupedBarSpec(
        title="Frames", source_key="port", x="Chassis Port", ys=["Frames Tx", "Frames Rx"]
    )
    df = pd.DataFrame(
        [
            {"Chassis Port": "1.1", "Frames Tx": 100, "Frames Rx": 90},
            {"Chassis Port": "1.2", "Frames Tx": 200, "Frames Rx": 180},
        ]
    )
    fig = render_chart(spec, df)
    assert len(fig.data) == 2
    assert all(t.type == "bar" for t in fig.data)
    assert {t.name for t in fig.data} == {"Frames Tx", "Frames Rx"}
    assert fig.layout.barmode == "group"


def test_heatmap_rank_axes_are_categorical() -> None:
    """Ranks are identities, not quantities: a numeric axis pads half a cell
    each side and ticks at -0.5, 0.5, ... between them."""
    spec = HeatmapSpec(title="t", source_key="qp", row="a", col="b", value="v")
    df = pd.DataFrame([{"a": 0, "b": 1, "v": 1}, {"a": 1, "b": 0, "v": 2}])
    fig = render_chart(spec, df)
    assert fig.layout.xaxis.type == "category"
    assert fig.layout.yaxis.type == "category"
