"""Plotly theme and color palettes for FabricGym visualizations.

Single source of truth for all visualization styling. Viewers should import
from here rather than defining their own palettes.
"""

from collections.abc import Iterable, Sequence

import plotly.graph_objects as go

# ---------------------------------------------------------------------------
# Color palettes
# ---------------------------------------------------------------------------

TOPOLOGY_COLORS: dict[str, str] = {
    "clos": "#2E86AB",
    "flat": "#A23B72",
    "fat-tree": "#F18F01",
    "leaf-spine": "#C73E1D",
    "unknown": "#808080",
}

WORKLOAD_COLORS: dict[str, str] = {
    "traffic": "#E63946",
    "connectivity": "#457B9D",
    "unknown": "#808080",
}

QUALITATIVE_PALETTE: tuple[str, ...] = (
    "#2E86AB",
    "#A23B72",
    "#F18F01",
    "#06A77D",
    "#D4AF37",
    "#E63946",
    "#457B9D",
    "#C73E1D",
)
"""The color cycle for categorical series on a light surface, as an immutable tuple.

Since: v1.0.0
"""

# ---------------------------------------------------------------------------
# Utilization thresholds
# ---------------------------------------------------------------------------

UTIL_GOOD = 80  # green: ≥80%
UTIL_WARN = 50  # orange: ≥50%
# red: <50%

UTIL_COLORS = {
    "good": "#2ca02c",
    "warn": "#ff7f0e",
    "bad": "#d62728",
}

# ---------------------------------------------------------------------------
# Plotly template
# ---------------------------------------------------------------------------

FABRICGYM_TEMPLATE = go.layout.Template(
    layout=go.Layout(
        font={"family": "Inter, -apple-system, BlinkMacSystemFont, sans-serif", "size": 12},
        colorway=list(QUALITATIVE_PALETTE),
        plot_bgcolor="#fafafa",
        paper_bgcolor="#ffffff",
        title={"font_size": 16, "x": 0.5, "xanchor": "center"},
        xaxis={
            "gridcolor": "#e0e0e0",
            "linecolor": "#cccccc",
            "zerolinecolor": "#cccccc",
        },
        yaxis={
            "gridcolor": "#e0e0e0",
            "linecolor": "#cccccc",
            "zerolinecolor": "#cccccc",
        },
        legend={
            "bordercolor": "#e0e0e0",
            "borderwidth": 1,
            "bgcolor": "rgba(255,255,255,0.8)",
        },
        hoverlabel={"font_size": 12},
        margin={"l": 60, "r": 30, "t": 60, "b": 60},
    )
)
"""The Plotly template for charts on a light surface.

Shared by every caller: do not mutate it. To change it, copy it first, for
example ``go.layout.Template(FABRICGYM_TEMPLATE)``.

Since: v1.0.0
"""


# Dark variant: same layout, on a dark surface. Its colorway is a separate palette stepped
# for a dark surface -- the light QUALITATIVE_PALETTE's darker hues sink below
# 3:1 contrast there. Each hue passes the dataviz validator against #1f2229
# (lightness band, CVD separation, contrast).
DARK_SURFACE = "#1f2229"
"""The background color of the dark theme's surface.

Since: v1.0.0
"""
DARK_QUALITATIVE_PALETTE: tuple[str, ...] = (
    "#3987e5",
    "#d95926",
    "#199e70",
    "#c98500",
    "#d55181",
    "#008300",
    "#9085e9",
    "#e66767",
)
"""The color cycle for categorical series on a dark surface, as an immutable tuple.

Since: v1.0.0
"""

FABRICGYM_DARK_TEMPLATE = go.layout.Template(
    layout=go.Layout(
        font={
            "family": "Inter, -apple-system, BlinkMacSystemFont, sans-serif",
            "size": 12,
            "color": "#e8e8e8",
        },
        colorway=list(DARK_QUALITATIVE_PALETTE),
        plot_bgcolor=DARK_SURFACE,
        paper_bgcolor=DARK_SURFACE,
        title={"font_size": 16, "x": 0.5, "xanchor": "center"},
        xaxis={
            "gridcolor": "#2c303a",
            "linecolor": "#3d4250",
            "zerolinecolor": "#3d4250",
        },
        yaxis={
            "gridcolor": "#2c303a",
            "linecolor": "#3d4250",
            "zerolinecolor": "#3d4250",
        },
        legend={
            "bordercolor": "#333844",
            "borderwidth": 1,
            "bgcolor": "rgba(31,34,41,0.8)",
        },
        hoverlabel={"font_size": 12},
        margin={"l": 60, "r": 30, "t": 60, "b": 60},
    )
)
"""The Plotly template for charts on the dark surface.

Shared by every caller: do not mutate it. To change it, copy it first, for
example ``go.layout.Template(FABRICGYM_DARK_TEMPLATE)``.

Since: v1.0.0
"""

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def get_topology_color(topology: str) -> str:
    """Get color for a topology type."""
    return TOPOLOGY_COLORS.get(topology.lower(), TOPOLOGY_COLORS["unknown"])


def get_workload_color(workload: str) -> str:
    """Get color for a workload type."""
    return WORKLOAD_COLORS.get(workload.lower(), WORKLOAD_COLORS["unknown"])


def apply_theme(fig: go.Figure) -> go.Figure:
    """Apply the FabricGym Plotly template to a figure."""
    fig.update_layout(template=FABRICGYM_TEMPLATE)
    return fig


def utilization_color(pct: float) -> str:
    """Return color based on utilization percentage."""
    if pct >= UTIL_GOOD:
        return UTIL_COLORS["good"]
    elif pct >= UTIL_WARN:
        return UTIL_COLORS["warn"]
    return UTIL_COLORS["bad"]


def stable_color_map(keys: Iterable[str], palette: Sequence[str] | None = None) -> dict[str, str]:
    """Build a deterministic name → color map cycling the palette.

    Order of ``keys`` determines color assignment; duplicates collapse to
    the first occurrence. ``palette`` defaults to QUALITATIVE_PALETTE.
    Pass the *union* of names that should share a palette across a
    multi-plot report so each name retains its color even when an
    individual plot is missing some of the names.
    """
    colors = palette or QUALITATIVE_PALETTE
    result: dict[str, str] = {}
    for key in keys:
        if key in result:
            continue
        result[key] = colors[len(result) % len(colors)]
    return result
