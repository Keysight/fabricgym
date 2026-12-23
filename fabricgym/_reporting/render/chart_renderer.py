"""Generic renderer for plugin-declared ChartSpec instances.

The plugin describes what it wants (typed Pydantic spec); this module owns
all plotly-touching code. Adding a new chart kind = one new spec variant in
``fabricgym/_domain/visualization.py`` + one new handler here.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import structlog

from fabricgym._domain.visualization import (
    BarSpec,
    CdfSpec,
    ChartSpec,
    ExpandableTableSpec,
    GroupedBarSpec,
    HeatmapSpec,
    LineSpec,
    ScatterSpec,
    TableSpec,
)
from fabricgym._reporting.render.core.formatting import format_duration_ns, format_msg_size
from fabricgym._reporting.render.core.themes import QUALITATIVE_PALETTE, apply_theme

logger = structlog.get_logger(__name__)


class ChartRenderError(ValueError):
    """Raised when a ChartSpec references columns missing from the DataFrame.

    Since: v1.0.0
    """


def _apply_where(spec: ChartSpec, df: pd.DataFrame) -> pd.DataFrame:
    if not spec.where:
        return df
    _require_columns(df, list(spec.where), f"{type(spec).__name__}({spec.title!r}) where")
    for col, value in spec.where.items():
        df = df[df[col] == value]
    return df


def render_chart(
    spec: ChartSpec,
    df: pd.DataFrame,
    color_map: dict[str, str] | None = None,
) -> go.Figure:
    """Dispatch to a per-variant handler based on ``spec.kind``.

    ``color_map`` pins group-name -> color for kinds with ``color_by`` so
    a group keeps its color across every chart in a report.

    Args:
        spec: The chart to draw.
        df: The data the chart reads its columns from.
        color_map: Group name to color, shared across the charts of one report;
            ``None`` lets the theme's palette assign colors.

    Returns:
        The drawn figure.

    Raises:
        ChartRenderError: ``spec`` names a column ``df`` does not have.

    Since: v1.0.0
    """
    df = _apply_where(spec, df)
    match spec:
        case CdfSpec():
            return _render_cdf(spec, df)
        case HeatmapSpec():
            return _render_heatmap(spec, df)
        case ScatterSpec():
            return _render_scatter(spec, df)
        case GroupedBarSpec():
            return _render_grouped_bar(spec, df)
        case LineSpec():
            return _render_line(spec, df, color_map)
        case BarSpec():
            return _render_bar(spec, df, color_map)
        case TableSpec():
            return _render_table(spec, df)
        case ExpandableTableSpec():
            raise ChartRenderError(
                "expandable_table is a report-internal spec rendered by the report layer, "
                "not a plugin-renderable chart kind"
            )
        case _:
            raise ChartRenderError(f"unsupported chart kind: {spec.kind!r}")


def _require_columns(df: pd.DataFrame, columns: list[str], context: str) -> None:
    missing = [c for c in columns if c not in df.columns]
    if missing:
        raise ChartRenderError(
            f"{context}: columns {missing!r} not in DataFrame (available: {sorted(df.columns)})"
        )


_PCT_STYLES: dict[float, tuple[str, str]] = {
    50.0: ("#2ca02c", "circle"),
    99.0: ("#d62728", "x"),
    99.9: ("#9467bd", "triangle-up"),
}


def _render_cdf(spec: CdfSpec, df: pd.DataFrame) -> go.Figure:
    required = list(spec.columns) + ([spec.color_by] if spec.color_by else [])
    _require_columns(df, required, f"CdfSpec({spec.title!r})")
    fig = go.Figure()

    groups: list[tuple[str | None, pd.DataFrame]]
    if spec.color_by:
        groups = [(str(name), g) for name, g in df.groupby(spec.color_by, sort=True, observed=True)]
    else:
        groups = [(None, df)]

    for group_name, group in groups:
        for col in spec.columns:
            sorted_vals = group[col].dropna().sort_values().to_numpy()
            n = len(sorted_vals)
            if n == 0:
                continue
            ys = (pd.Series(range(1, n + 1)) / n).to_numpy()
            trace_name = group_name if group_name is not None else col
            fig.add_trace(go.Scatter(x=sorted_vals, y=ys, mode="lines", name=trace_name))
            for p in spec.percentiles:
                value = float(np.percentile(sorted_vals, p))
                color, symbol = _PCT_STYLES.get(float(p), ("#808080", "circle"))
                prefix = f"{trace_name} " if group_name is not None else ""
                # Marker y is the nominal percentile level, not the empirical
                # CDF step — matches the shipped 4.1.3 behavior where the
                # marker/legend communicate the percentile VALUE, not a point
                # on the staircase.
                fig.add_trace(
                    go.Scatter(
                        x=[value],
                        y=[p / 100.0],
                        mode="markers",
                        marker={
                            "color": color,
                            "size": 10,
                            "symbol": symbol,
                            "line": {"width": 1, "color": "#333"},
                        },
                        name=f"{prefix}P{p:g} = {value:.4f} s",
                        showlegend=True,
                    )
                )
            # stat_markers assumes a single ungrouped column (the FCT detail use);
            # with color_by + multiple columns these lines would repeat per group.
            if spec.stat_markers:
                stat_vals = {
                    "Min": float(sorted_vals[0]),
                    "Avg": float(np.mean(sorted_vals)),
                    "Max": float(sorted_vals[-1]),
                }
                stat_colors = {"Min": "#1f77b4", "Avg": "#ff7f0e", "Max": "#8c564b"}
                for stat_label, stat_val in stat_vals.items():
                    fig.add_vline(
                        x=stat_val,
                        line_dash="dash",
                        line_color=stat_colors[stat_label],
                        annotation_text=f"{stat_label}={stat_val:.4f}s",
                        annotation_position="top",
                    )

    xaxis: dict[str, object] = {"type": spec.x_scale}
    if spec.x_scale == "log":
        # Plotly's default SI suffixes (k, M, ...) read as unit prefixes on a
        # latency axis; power-of-ten labels are unambiguous.
        xaxis["exponentformat"] = "power"
        if spec.x_format == "duration_ns":
            pooled = pd.concat([df[c] for c in spec.columns]).dropna()
            pooled = pooled[pooled > 0]
            if not pooled.empty:
                # Unit-scaled decade ticks (100 ns, 1 µs, ... 1 s) spanning the data.
                lo = math.floor(math.log10(float(pooled.min())))
                hi = math.ceil(math.log10(float(pooled.max())))
                vals = [10.0**k for k in range(lo, hi + 1)]
                xaxis["tickvals"] = vals
                xaxis["ticktext"] = [format_duration_ns(v) for v in vals]
    fig.update_layout(
        title=spec.title,
        xaxis_title=spec.x_axis,
        yaxis_title="CDF",
        xaxis=xaxis,
    )
    if spec.percentiles:
        fig.update_layout(yaxis_range=[0, 1.05])
    # No apply_theme: CDF is shared with the plugin chart path, which has
    # never been themed — keep plugin rendering byte-identical.
    return fig


def _nice_ticks(lo: float, hi: float, max_ticks: int = 6) -> list[float]:
    """Evenly spaced ticks at a "nice" step (1/2/2.5/5 x 10^k) covering [lo, hi]."""
    span = hi - lo
    if span <= 0:
        return [lo]
    magnitude = 10.0 ** math.floor(math.log10(span / max_ticks))
    step = magnitude
    for mantissa in (1.0, 2.0, 2.5, 5.0, 10.0):
        step = mantissa * magnitude
        if span / step <= max_ticks:
            break
    first = math.ceil(lo / step)
    last = math.floor(hi / step)
    return [k * step for k in range(first, last + 1)]


def _render_heatmap(spec: HeatmapSpec, df: pd.DataFrame) -> go.Figure:
    _require_columns(df, [spec.row, spec.col, spec.value], f"HeatmapSpec({spec.title!r})")
    pivot = df.pivot_table(
        index=spec.row,
        columns=spec.col,
        values=spec.value,
        aggfunc=spec.agg,
        fill_value=0,
    )
    zmin: float | None = None
    zmax: float | None = None
    if spec.value_range_columns:
        _require_columns(
            df, spec.value_range_columns, f"HeatmapSpec({spec.title!r}) value_range_columns"
        )
        block = df[spec.value_range_columns]
        zmin = float(block.min().min())
        zmax = float(block.max().max())
    colorbar: dict[str, object] = {"title": spec.value_label or spec.value}
    if spec.value_format == "duration_ns" and pivot.size:
        # Unit-scaled tick labels (800 ns, 1.2 µs, ...) over the color range.
        lo = zmin if zmin is not None else float(pivot.values.min())
        hi = zmax if zmax is not None else float(pivot.values.max())
        ticks = _nice_ticks(lo, hi)
        colorbar["tickvals"] = ticks
        colorbar["ticktext"] = [format_duration_ns(v) for v in ticks]
    fig = go.Figure(
        data=go.Heatmap(
            z=pivot.values,
            x=pivot.columns,
            y=pivot.index,
            colorscale=spec.colorscale,
            colorbar=colorbar,
            zmin=zmin,
            zmax=zmax,
        )
    )
    fig.update_layout(
        title=spec.title,
        xaxis_title=spec.col,
        yaxis_title=spec.row,
    )
    # Rows and columns are identities (ranks, ports), not quantities: a
    # numeric axis pads half a cell each side and ticks at -0.5, 0.5, ...
    fig.update_xaxes(type="category")
    fig.update_yaxes(type="category")
    return fig


def _render_scatter(spec: ScatterSpec, df: pd.DataFrame) -> go.Figure:
    required = [spec.x, spec.y]
    if spec.size:
        required.append(spec.size)
    _require_columns(df, required, f"ScatterSpec({spec.title!r})")

    marker_kwargs: dict = {}
    if spec.size:
        sizes = df[spec.size].clip(lower=0) + 4
        marker_kwargs.update(
            size=sizes,
            sizemode="area",
            sizeref=max(1, sizes.max() / 40),
        )

    text: list[str] | None = None
    hovertemplate: str | None = None
    if spec.label_template is not None:
        # Build labels via str.format_map per row; surface missing-column
        # references as ChartRenderError instead of bare KeyError so all
        # renderer failures share a single exception type for callers.
        try:
            text = [spec.label_template.format_map(row) for row in df.to_dict(orient="records")]
        except KeyError as e:
            raise ChartRenderError(
                f"ScatterSpec({spec.title!r}): label_template references column "
                f"{e.args[0]!r} not in source table; available: {sorted(df.columns)}"
            ) from e
        hovertemplate = f"%{{text}}<br>{spec.x}: %{{x}}<br>{spec.y}: %{{y}}<extra></extra>"

    fig = go.Figure(
        data=go.Scatter(
            x=df[spec.x],
            y=df[spec.y],
            mode="markers",
            marker=marker_kwargs or None,
            text=text,
            hovertemplate=hovertemplate,
        )
    )
    fig.update_layout(
        title=spec.title,
        xaxis_title=spec.x,
        yaxis_title=spec.y,
    )
    return fig


def _render_grouped_bar(spec: GroupedBarSpec, df: pd.DataFrame) -> go.Figure:
    _require_columns(df, [spec.x, *spec.ys], f"GroupedBarSpec({spec.title!r})")
    fig = go.Figure()
    xs = df[spec.x].astype(str)
    for y in spec.ys:
        fig.add_trace(go.Bar(x=xs, y=df[y], name=y))
    fig.update_layout(
        title=spec.title,
        xaxis_title=spec.x,
        barmode="group",
    )
    return fig


def _render_bar(spec: BarSpec, df: pd.DataFrame, color_map: dict[str, str] | None) -> go.Figure:
    required = [spec.x, spec.y] + ([spec.color_by] if spec.color_by else [])
    _require_columns(df, required, f"BarSpec({spec.title!r})")
    fig = go.Figure()
    if spec.color_by:
        # observed=True: an ordered-categorical color_by (e.g. size labels)
        # must not emit empty traces for categories dropped by a filter, and
        # it silences pandas' observed-default FutureWarning (matches _render_line).
        for i, (name, group) in enumerate(df.groupby(spec.color_by, sort=True, observed=True)):
            # default_single_series: show only the first series; the rest start
            # as legendonly so a busy chart opens with one series and the viewer
            # clicks legend entries to overlay more.
            visible: bool | str = "legendonly" if spec.default_single_series and i > 0 else True
            fig.add_trace(
                go.Bar(
                    x=group[spec.x],
                    y=group[spec.y],
                    name=str(name),
                    marker_color=_group_color(str(name), i, color_map),
                    visible=visible,
                )
            )
    else:
        fig.add_trace(go.Bar(x=df[spec.x], y=df[spec.y]))
    fig.update_layout(
        title=spec.title,
        barmode=spec.barmode,
        xaxis_title=spec.x_axis or spec.x,
        yaxis_title=spec.y_axis or spec.y,
    )
    fig = apply_theme(fig)
    if spec.default_single_series:
        # legend.itemclick config is the no-JS fallback; the report's page
        # script (keyed off this meta sentinel) overrides single-click to
        # always isolate the clicked series and shift-click to add/remove one,
        # which Plotly's native toggleothers cannot express.
        fig.update_layout(
            legend={"itemclick": "toggleothers", "itemdoubleclick": "toggle"},
            meta="legendSingleSelect",
        )
    if spec.rangeslider:
        fig.update_xaxes(rangeslider_visible=True)
    # Anchor a labeled tick at the first x value so a filtered start (e.g. the
    # steady-state view beginning at iteration W+1) is clearly marked rather
    # than lost to auto-chosen ticks. Numeric x only; categorical x (e.g. tier)
    # is left to autorange.
    if not df.empty:
        x_min: float | None
        x_max: float | None
        try:
            x_min = float(df[spec.x].min())
            x_max = float(df[spec.x].max())
        except (TypeError, ValueError):
            x_min = x_max = None
        if x_min is not None and x_max is not None and x_max > x_min:
            # Round the ~10-interval raw step up to a "nice" cadence so ticks
            # land on whole tens/fives, not the raw 8.9 -> 9 the start offset
            # would otherwise impose.
            raw = max(1.0, (x_max - x_min) / 10)
            step = next(
                (c for c in (1, 2, 5, 10, 20, 25, 50, 100, 200, 500, 1000) if c >= raw),
                1000,
            )
            # First tick is a one-off anchored at the true start (e.g. 11);
            # subsequent ticks follow the round cadence (20, 30, 40, ...). Skip
            # the first multiple if it would crowd the start tick.
            ticks: list[float] = [x_min]
            m = (int(x_min) // step) * step + step
            while m <= x_max:
                if m - x_min >= step / 2:
                    ticks.append(float(m))
                m += step
            fig.update_xaxes(
                tickmode="array",
                tickvals=ticks,
                ticktext=[str(int(t)) for t in ticks],
            )
    return fig


_TABLE_HEADER_PX = 32
_TABLE_CELL_PX = 28


def _render_table(spec: TableSpec, df: pd.DataFrame) -> go.Figure:
    # Imported here: table_cells reuses this module's column and where helpers.
    from fabricgym._reporting.render.table_cells import table_cells

    cells = table_cells(spec, df)
    n_rows = len(cells.rows)
    col_values = [[row[i].text for row in cells.rows] for i in range(len(cells.labels))]
    default_colors = ["#f0f4f8" if i % 2 == 0 else "#ffffff" for i in range(n_rows)]
    fill_colors = [
        [row[i].fill or default_colors[r] for r, row in enumerate(cells.rows)]
        for i in range(len(cells.labels))
    ]

    fig = go.Figure(
        data=[
            go.Table(
                header={
                    "values": [f"<b>{c.label}</b>" for c in spec.columns],
                    "fill_color": "#1a2332",
                    "font": {"color": "white", "size": 12},
                    "align": "center",
                    "height": _TABLE_HEADER_PX,
                },
                cells={
                    "values": col_values,
                    "fill_color": fill_colors,
                    "align": "center",
                    "height": _TABLE_CELL_PX,
                },
            )
        ]
    )
    # The height is exactly what is drawn: any budget beyond it shows as
    # blank space under the last row, and a per-row excess grows with the table.
    margin = {"l": 10, "r": 10, "t": 60, "b": 10}
    fig.update_layout(
        title=spec.title,
        height=margin["t"] + _TABLE_HEADER_PX + n_rows * _TABLE_CELL_PX + margin["b"],
        margin=margin,
    )
    return apply_theme(fig)


def _group_color(name: str, index: int, color_map: dict[str, str] | None) -> str:
    if color_map is not None and name in color_map:
        return color_map[name]
    return QUALITATIVE_PALETTE[index % len(QUALITATIVE_PALETTE)]


def _rgba(hex_color: str, alpha: float) -> str:
    """#rrggbb -> rgba(...) with the given alpha; passthrough otherwise."""
    if hex_color.startswith("#") and len(hex_color) == 7:
        r, g, b = (int(hex_color[i : i + 2], 16) for i in (1, 3, 5))
        return f"rgba({r},{g},{b},{alpha})"
    return hex_color


def _render_line(spec: LineSpec, df: pd.DataFrame, color_map: dict[str, str] | None) -> go.Figure:
    required = [spec.x, spec.y]
    if spec.color_by:
        required.append(spec.color_by)
    if spec.ci_lower:
        required.append(spec.ci_lower)
    if spec.ci_upper:
        required.append(spec.ci_upper)
    if spec.shade_column:
        required.append(spec.shade_column)
    _require_columns(df, required, f"LineSpec({spec.title!r})")

    fig = go.Figure()
    mode = "lines+markers" if spec.markers else "lines"

    if spec.color_by:
        # observed=True: an ordered-categorical color_by (e.g. size labels)
        # must not emit empty traces for categories dropped by a filter.
        groups = [(str(name), g) for name, g in df.groupby(spec.color_by, sort=True, observed=True)]
    else:
        groups = [(spec.y, df)]

    fill_zero = spec.fill_zero
    if fill_zero and len(groups) > 1:
        logger.warning(
            "fill_zero ignored: multiple color_by groups would overlap", title=spec.title
        )
        fill_zero = False

    for i, (name, group) in enumerate(groups):
        group = group.sort_values(spec.x)
        color = _group_color(name, i, color_map)
        if spec.ci_lower and spec.ci_upper:
            # Lower bound first, then upper filled back to it.
            fig.add_trace(
                go.Scatter(
                    x=group[spec.x],
                    y=group[spec.ci_lower],
                    mode="lines",
                    line={"width": 0, "color": color},
                    showlegend=False,
                    hoverinfo="skip",
                )
            )
            fig.add_trace(
                go.Scatter(
                    x=group[spec.x],
                    y=group[spec.ci_upper],
                    mode="lines",
                    line={"width": 0, "color": color},
                    fill="tonexty",
                    fillcolor=_rgba(color, 0.25),
                    showlegend=False,
                    hoverinfo="skip",
                )
            )
        trace_kwargs: dict = {
            "x": group[spec.x],
            "y": group[spec.y],
            "mode": mode,
            "name": name,
            "line": {"color": color},
        }
        if fill_zero:
            trace_kwargs["fill"] = "tozeroy"
        if spec.x_format == "msg_size":
            trace_kwargs["customdata"] = [format_msg_size(v) for v in group[spec.x]]
            trace_kwargs["hovertemplate"] = (
                f"{name}<br>Size: %{{customdata}}<br>{spec.y}: %{{y:.4f}}<extra></extra>"
            )
        fig.add_trace(go.Scatter(**trace_kwargs))

    if spec.hline is not None:
        fig.add_hline(y=spec.hline, line_dash="dash", line_color="#808080")
    if spec.shade_column:
        shaded = df[df[spec.shade_column] == True]  # noqa: E712 — pandas elementwise
        if not shaded.empty:
            fig.add_vrect(
                x0=float(shaded[spec.x].min()),
                x1=float(shaded[spec.x].max()),
                fillcolor="#ff9800",
                opacity=0.12,
                line_width=0,
                annotation_text=spec.shade_label or None,
                annotation_position="top left",
            )

    fig.update_layout(
        title=spec.title,
        xaxis_title=spec.x_axis or spec.x,
        yaxis_title=spec.y_axis or spec.y,
        showlegend=len(groups) > 1,
    )
    if spec.x_format == "msg_size":
        vals = sorted({float(v) for v in df[spec.x].dropna()})
        fig.update_xaxes(type="log", tickvals=vals, ticktext=[format_msg_size(v) for v in vals])
    if spec.rangeslider:
        fig.update_xaxes(rangeslider_visible=True)
    _apply_y_range(spec, df, fig)
    return apply_theme(fig)


def _apply_y_range(spec: LineSpec, df: pd.DataFrame, fig: go.Figure) -> None:
    """Pin the y-axis per ``y_floor``/``y_ceil_step``; no-op when unset or
    when there is no finite data to derive a ceiling from."""
    if spec.y_ceil_step is not None:
        y_max = df[spec.y].max()
        if pd.isna(y_max):
            return
        step = spec.y_ceil_step
        ceiling = (np.floor(float(y_max) / step) + 1) * step
        if spec.y_floor is None:
            fig.update_yaxes(range=[None, ceiling], autorange="min")
        else:
            fig.update_yaxes(range=[spec.y_floor, ceiling])
    elif spec.y_floor is not None:
        fig.update_yaxes(range=[spec.y_floor, None], autorange="max")
