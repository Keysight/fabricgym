"""Tests for the plugin visualization descriptor models."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from fabricgym._domain.visualization import (
    CdfSpec,
    DiffSpec,
    GroupedBarSpec,
    HeatmapSpec,
    ScatterSpec,
    parse_chart_spec,
)


def test_cdf_spec_minimal_fields() -> None:
    spec = CdfSpec(
        kind="cdf",
        title="Lat CDF",
        source_key="qp",
        columns=["Min latency (ns)"],
        x_axis="Latency (ns)",
    )
    assert spec.x_scale == "linear"
    assert spec.columns == ["Min latency (ns)"]


def test_cdf_spec_log_scale() -> None:
    spec = CdfSpec(kind="cdf", title="t", source_key="qp", columns=["c"], x_axis="x", x_scale="log")
    assert spec.x_scale == "log"


def test_cdf_spec_rejects_invalid_scale() -> None:
    with pytest.raises(ValidationError):
        CdfSpec(
            kind="cdf",
            title="t",
            source_key="qp",
            columns=["c"],
            x_axis="x",
            x_scale="bogus",  # type: ignore[arg-type]  # intentionally invalid literal to exercise ValidationError
        )


def test_heatmap_spec_defaults() -> None:
    spec = HeatmapSpec(
        kind="heatmap",
        title="t",
        source_key="qp",
        row="Source Rank",
        col="Destination Rank",
        value="Frames ReTx",
    )
    assert spec.agg == "sum"
    assert spec.colorscale == "Reds"


def test_scatter_spec_optional_size_and_label() -> None:
    spec = ScatterSpec(kind="scatter", title="t", source_key="qp", x="CNP Tx", y="NACK Rx")
    assert spec.size is None
    assert spec.label_template is None


def test_grouped_bar_spec_requires_ys() -> None:
    spec = GroupedBarSpec(
        kind="grouped_bar",
        title="t",
        source_key="port",
        x="Chassis Port",
        ys=["Frames Tx", "Frames Rx"],
    )
    assert spec.ys == ["Frames Tx", "Frames Rx"]


def test_diff_spec_defaults() -> None:
    spec = DiffSpec(source_key="qp", group_by=["Source Rank"], label_template="rank {Source Rank}")
    assert spec.metrics is None
    assert spec.agg == "sum"


def test_parse_chart_spec_discriminates_on_kind() -> None:
    payload = {"kind": "cdf", "title": "t", "source_key": "qp", "columns": ["c"], "x_axis": "x"}
    spec = parse_chart_spec(payload)
    assert isinstance(spec, CdfSpec)


def test_parse_chart_spec_rejects_unknown_kind() -> None:
    with pytest.raises(ValidationError):
        parse_chart_spec({"kind": "violin", "title": "t", "source_key": "qp"})


def test_parse_chart_spec_round_trips_fields() -> None:
    """Validate that defaults and explicit fields survive the adapter."""
    payload = {
        "kind": "heatmap",
        "title": "t",
        "source_key": "qp",
        "row": "r",
        "col": "c",
        "value": "v",
        "agg": "mean",
    }
    spec = parse_chart_spec(payload)
    assert isinstance(spec, HeatmapSpec)
    assert spec.row == "r"
    assert spec.col == "c"
    assert spec.value == "v"
    assert spec.agg == "mean"
    assert spec.colorscale == "Reds"  # default survives


def test_heatmap_spec_rejects_invalid_agg() -> None:
    with pytest.raises(ValidationError):
        HeatmapSpec(
            kind="heatmap",
            title="t",
            source_key="qp",
            row="r",
            col="c",
            value="v",
            agg="median",  # type: ignore[arg-type]
        )


def test_diff_spec_rejects_invalid_agg() -> None:
    with pytest.raises(ValidationError):
        DiffSpec(
            source_key="qp",
            group_by=["a"],
            label_template="{a}",
            agg="median",  # type: ignore[arg-type]
        )


def test_cdf_spec_rejects_empty_columns() -> None:
    with pytest.raises(ValidationError):
        CdfSpec(kind="cdf", title="t", source_key="qp", columns=[], x_axis="x")


# ---------------------------------------------------------------------------
# New specs: LineSpec, BarSpec, TableSpec, CdfSpec extensions
# ---------------------------------------------------------------------------


def test_line_spec_parses_with_defaults() -> None:
    spec = parse_chart_spec(
        {
            "kind": "line",
            "title": "Bandwidth",
            "source_key": "sweep_summary",
            "x": "message_size_mb",
            "y": "effective_bandwidth_gbps",
        }
    )
    assert spec.kind == "line"  # type: ignore[union-attr]
    assert spec.color_by is None  # type: ignore[union-attr]
    assert spec.where is None
    assert spec.markers is False  # type: ignore[union-attr]
    assert spec.x_format == "plain"  # type: ignore[union-attr]


def test_line_spec_full_options() -> None:
    spec = parse_chart_spec(
        {
            "kind": "line",
            "title": "Stability",
            "source_key": "iteration_samples",
            "x": "iteration",
            "y": "pct_deviation_from_steady",
            "color_by": "data_size_label",
            "hline": 0.0,
            "shade_column": "is_warmup",
            "shade_label": "warm-up",
            "where": {"is_warmup": False},
        }
    )
    assert spec.shade_column == "is_warmup"  # type: ignore[union-attr]
    assert spec.where == {"is_warmup": False}


def test_bar_spec_parses() -> None:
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
    assert spec.barmode == "stack"  # type: ignore[union-attr]


def test_table_spec_parses_with_threshold_styling() -> None:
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
                "bands": [{"min": 80, "color": "#e8f5e9"}, {"min": 0, "color": "#ffebee"}],
            },
        }
    )
    assert spec.columns[0].col == "fabric"  # type: ignore[union-attr]
    assert spec.threshold_styling.bands[0].min == 80  # type: ignore[union-attr]


def test_cdf_spec_gains_color_by_and_percentiles() -> None:
    spec = parse_chart_spec(
        {
            "kind": "cdf",
            "title": "FCT",
            "source_key": "fct_samples",
            "columns": ["fct_s"],
            "x_axis": "FCT (seconds)",
            "color_by": "fabric",
            "percentiles": [50, 95, 99],
        }
    )
    assert spec.percentiles == [50, 95, 99]  # type: ignore[union-attr]


def test_cdf_spec_backward_compatible() -> None:
    # The exact shape plugins declare today must keep parsing unchanged.
    spec = parse_chart_spec(
        {
            "kind": "cdf",
            "title": "Latency",
            "source_key": "qp_latencies",
            "columns": ["min_us", "avg_us"],
            "x_axis": "Latency (us)",
        }
    )
    assert spec.color_by is None  # type: ignore[union-attr]
    assert spec.percentiles == []  # type: ignore[union-attr]


def test_expandable_table_spec_parses_with_cdf_detail() -> None:
    from fabricgym._domain.visualization import ExpandableTableSpec, parse_chart_spec

    spec = parse_chart_spec(
        {
            "kind": "expandable_table",
            "title": "FCT Min / Avg / Max per Message Size",
            "source_key": "sweep_summary",
            "row_key_column": "message_size_mb",
            "detail_filter_column": "message_size_mb",
            "columns": [
                {"col": "data_size_label", "label": "Message Size"},
                {"col": "fct_min", "label": "Min FCT (s)", "format": ".6f"},
            ],
            "detail": {
                "kind": "cdf",
                "title": "FCT Distribution",
                "source_key": "fct_samples",
                "columns": ["fct_s"],
                "x_axis": "FCT (seconds)",
                "percentiles": [50.0, 99.0, 99.9],
                "stat_markers": True,
            },
        }
    )
    assert isinstance(spec, ExpandableTableSpec)
    assert spec.row_key_column == "message_size_mb"
    assert spec.detail_filter_column == "message_size_mb"
    assert spec.detail.kind == "cdf"
    assert spec.detail.stat_markers is True
    assert [c.col for c in spec.columns] == ["data_size_label", "fct_min"]
