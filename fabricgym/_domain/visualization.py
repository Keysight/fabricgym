"""Typed descriptors for plugin-declared visualizations.

Plugins declare instances of these on their ``WorkloadDefinition`` to
describe what charts and diffs fabricgym should render from their tabular
artifacts. The plugin does not import plotly — these are pure data
descriptors that the fabricgym renderer consumes.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    Field,
    TypeAdapter,
    ValidationInfo,
    field_validator,
    model_validator,
)


class _SpecBase(BaseModel):
    """Common metadata for all chart specs."""

    title: str = Field(
        description="Heading drawn above the chart or table; also names the spec in render errors."
    )
    source_key: str | None = Field(
        None,
        min_length=1,
        description=(
            "Plugin per-trial artifact kind: a key into "
            "`manifest.artifacts.plugins[<ns>].trials[].files`. A panel's chart "
            'sets `"panel"`, meaning the panel\'s own query result. Report charts instead '
            "use `source` (a qualified source name) or `role` (a portable role contract); "
            "exactly one of the three must be set, and none may be blank."
        ),
    )
    source: str | None = Field(
        None,
        min_length=1,
        description="Qualified source name a report chart binds to directly.",
    )
    role: str | None = Field(
        None,
        min_length=1,
        description=(
            "Portable role contract a report chart binds to, satisfied by whichever "
            "provider fills the role."
        ),
    )
    where: dict[str, str | int | float | bool] | None = Field(
        None,
        description=(
            "Optional equality row-filter applied to the source table before rendering, "
            'e.g. `{"role": "ingress"}` or `{"is_largest_size": true}`. Every key must be '
            "a column of the table; rows must match all pairs."
        ),
    )

    @field_validator("source_key", "source", "role", mode="after")
    @classmethod
    def _reject_blank(cls, value: str | None, info: ValidationInfo) -> str | None:
        """``min_length=1`` alone still admits whitespace-only strings like
        ``" "``; reject those too so a blank binding fails loudly here
        rather than as a confusing "no such source" at lookup time."""
        if value is not None and not value.strip():
            raise ValueError(f"{info.field_name} must not be blank")
        return value

    @model_validator(mode="after")
    def _exactly_one_binding(self) -> "_SpecBase":
        set_fields = [
            name
            for name, value in (
                ("source_key", self.source_key),
                ("source", self.source),
                ("role", self.role),
            )
            if value is not None
        ]
        if len(set_fields) != 1:
            supplied = ", ".join(set_fields) if set_fields else "none"
            raise ValueError(
                f"Exactly one of source_key, source, or role must be set (supplied: {supplied})."
            )
        return self

    @property
    def binding(self) -> str:
        """Whichever of source_key / source / role is set."""
        value = self.source_key or self.source or self.role
        assert value is not None, (
            "binding invariant violated: none of source_key/source/role is "
            "set despite _exactly_one_binding validation"
        )
        return value


class CdfSpec(_SpecBase):
    """CDF of one or more numeric columns from a single source table.

    Each curve is the empirical CDF of one column's non-null values, with the
    y-axis fixed at 0..1 and titled ``CDF``. Use it for latency and completion
    time distributions; for a value over a sweep use `LineSpec`. It is the
    only kind an `ExpandableTableSpec` row can expand into.

    Since: v1.0.0
    """

    kind: Literal["cdf"] = Field(
        "cdf",
        description="Discriminator that selects this spec in the `ChartSpec` union; always `cdf`.",
    )
    columns: list[str] = Field(
        ...,
        min_length=1,
        description=(
            "Numeric columns to plot, one curve each (per `color_by` group when that is "
            "set). Nulls are dropped; a column with no values draws nothing."
        ),
    )
    x_axis: str = Field(description="X-axis title (required; the y-axis always reads `CDF`).")
    x_scale: Literal["linear", "log"] = Field(
        "linear",
        description=(
            "`linear` or `log` x-axis. `log` labels ticks as powers of ten and is what "
            '`x_format="duration_ns"` tick labels apply to.'
        ),
    )
    x_format: Literal["plain", "duration_ns"] = "plain"
    """``duration_ns``: x values are durations in nanoseconds; log-scale
    decade ticks render unit-scaled (100 ns, 1 µs, 10 µs, ... 1 s)."""
    color_by: str | None = None
    """Render one CDF per distinct value of this column."""
    percentiles: list[float] = Field(default_factory=list)
    """Percentile markers on the curve with values in the legend."""
    stat_markers: bool = False
    """Draw dashed Min / Avg / Max vertical reference lines on the curve. Avg
    is the mean, which no percentile can express."""


class HeatmapSpec(_SpecBase):
    """Pivot of a table on (row × col) with ``value`` as cell value.

    Rows that share a (row, col) cell are combined with ``agg``; a cell with
    no rows reads 0. Use it for pairwise matrices such as rank-to-rank or
    port-by-queue counts; for two numeric columns against each other use
    `ScatterSpec`.

    Since: v1.0.0
    """

    kind: Literal["heatmap"] = Field(
        "heatmap",
        description="Discriminator that selects this spec in the `ChartSpec` union; always `heatmap`.",
    )
    row: str = Field(
        description="Column whose distinct values become the rows (y-axis); also the y-axis title."
    )
    col: str = Field(
        description=(
            "Column whose distinct values become the columns (x-axis); also the x-axis title."
        )
    )
    value: str = Field(
        description="Numeric column aggregated into each cell; the colorbar title by default."
    )
    agg: Literal["sum", "mean", "max", "min"] = Field(
        "sum", description="How the `value`s of rows sharing one cell combine."
    )
    colorscale: str = Field("Reds", description="Plotly colorscale name, e.g. `Reds` or `Viridis`.")
    value_range_columns: list[str] | None = None
    """When set, the color range (zmin/zmax) spans the combined min/max of
    these raw columns instead of this heatmap's own cell values — lets a
    Min/Avg/Max trio share one comparable color scale."""
    value_format: Literal["plain", "duration_ns"] = "plain"
    """``duration_ns``: cell values are durations in nanoseconds; colorbar
    ticks render unit-scaled (800 ns, 1.2 µs, ...)."""
    value_label: str | None = None
    """Colorbar title override; defaults to ``value``."""


class ScatterSpec(_SpecBase):
    """Scatter plot of two columns with optional marker-size and per-point label.

    One marker per row, no grouping. Use it to show how two per-row measures
    relate (one point per flow or rank pair); for a value over an ordered x
    use `LineSpec`.

    Since: v1.0.0
    """

    kind: Literal["scatter"] = Field(
        "scatter",
        description="Discriminator that selects this spec in the `ChartSpec` union; always `scatter`.",
    )
    x: str = Field(description="Column plotted on the x-axis; also the x-axis title.")
    y: str = Field(description="Column plotted on the y-axis; also the y-axis title.")
    size: str | None = Field(
        None,
        description=(
            "Optional numeric column scaling each marker's area (negatives clip to 0). "
            "None draws every marker the same size."
        ),
    )
    label_template: str | None = None
    """``str.format``-style template applied per-row to build hover labels.

    Example: ``"rank {Source Rank} → {Destination Rank}"`` — each token in
    braces names a column in the source table.
    """


class GroupedBarSpec(_SpecBase):
    """Grouped bar chart: one bar group per ``x`` value, one bar per column in ``ys``.

    The wide-form counterpart of `BarSpec`: use it when each series is its
    own column (e.g. ``tx_gbps`` and ``rx_gbps``); use `BarSpec` with
    ``color_by`` when series are rows distinguished by a label column.

    Since: v1.0.0
    """

    kind: Literal["grouped_bar"] = Field(
        "grouped_bar",
        description="Discriminator that selects this spec in the `ChartSpec` union; always `grouped_bar`.",
    )
    x: str = Field(
        description="Column whose values, read as text, label the bar groups; the x-axis title."
    )
    ys: list[str] = Field(
        ...,
        min_length=1,
        description="Value columns, one bar series each, named after the column.",
    )


class LineSpec(_SpecBase):
    """Line chart over a long-form table, one trace per ``color_by`` value.

    Each trace is sorted by ``x``. Beyond the line itself it can draw a
    confidence band (``ci_lower``/``ci_upper``), a reference line (``hline``),
    a shaded x-range (``shade_column``) and a pinned y-range (``y_floor``,
    ``y_ceil_step``). It is the usual chart for a panel's time
    series and for message-size sweeps.

    Since: v1.0.0
    """

    kind: Literal["line"] = Field(
        "line",
        description="Discriminator that selects this spec in the `ChartSpec` union; always `line`.",
    )
    x: str = Field(description="Column plotted on the x-axis; each trace is sorted by it.")
    y: str = Field(description="Column plotted on the y-axis.")
    color_by: str | None = Field(
        None,
        description=(
            "Column whose distinct values each get one trace, in sorted order; a group "
            "keeps its color across a report's charts. None draws one trace named after "
            "`y`. The legend shows only with more than one trace."
        ),
    )
    ci_lower: str | None = Field(
        None,
        description=(
            "Lower-bound column of the error band around `y`; the band is drawn only "
            "when `ci_upper` is set too."
        ),
    )
    ci_upper: str | None = None
    """Column pair rendered as an asymmetric error band around ``y``."""
    markers: bool = Field(False, description="Mark each data point as well as drawing the line.")
    hline: float | None = None
    """Dashed horizontal reference line (e.g. 0% deviation, ratio 1.0)."""
    shade_column: str | None = None
    """Boolean column; the x-range where it is true renders as a shaded
    vrect (e.g. ``is_warmup``)."""
    shade_label: str = Field(
        "", description="Annotation text on the `shade_column` region; empty for none."
    )
    x_format: Literal["plain", "msg_size"] = "plain"
    """``msg_size``: log x-axis with one human-readable tick per distinct
    x value (message-size sweeps)."""
    fill_zero: bool = False
    """Fill the area to y=0 (single-trace area charts like 4.2.2)."""
    y_floor: float | None = None
    """Pin the y-axis minimum (e.g. 1.0 for ratio charts whose floor is 1
    by definition); the max still autoranges unless ``y_ceil_step`` is set."""
    y_ceil_step: float | None = Field(None, gt=0)
    """Data-driven y-axis max: the next multiple of this step strictly
    greater than the largest plotted y value. Keeps near-floor data looking
    flat without ever clipping an outlier."""
    rangeslider: bool = Field(
        False, description="Show Plotly's draggable x-axis range slider under the chart."
    )
    x_axis: str | None = Field(None, description="X-axis title; None uses the `x` column name.")
    y_axis: str | None = Field(None, description="Y-axis title; None uses the `y` column name.")


class BarSpec(_SpecBase):
    """Bar chart over a long-form table (contrast GroupedBarSpec, which is
    wide-form: one column per series).

    Series are rows told apart by ``color_by``. A numeric x-axis gets a
    labelled tick at its first value, so a chart filtered to start mid-range
    (e.g. after warm-up iterations) shows where it starts.

    Since: v1.0.0
    """

    kind: Literal["bar"] = Field(
        "bar",
        description="Discriminator that selects this spec in the `ChartSpec` union; always `bar`.",
    )
    x: str = Field(description="Column plotted on the x-axis.")
    y: str = Field(description="Column giving each bar's height.")
    color_by: str | None = Field(
        None,
        description=(
            "Column whose distinct values each get one bar series, in sorted order; a "
            "group keeps its color across a report's charts. None draws one series."
        ),
    )
    barmode: Literal["group", "stack"] = Field(
        "group",
        description="`group` sets series' bars side by side; `stack` stacks them.",
    )
    rangeslider: bool = False
    """Show Plotly's native draggable x-axis range slider (window into a long
    iteration sweep)."""
    default_single_series: bool = False
    """With ``color_by``, start with only the first series visible and the rest
    as ``legendonly`` — the chart opens uncluttered and the viewer clicks legend
    entries to overlay more series. No effect without ``color_by``."""
    x_axis: str | None = Field(None, description="X-axis title; None uses the `x` column name.")
    y_axis: str | None = Field(None, description="Y-axis title; None uses the `y` column name.")


class TableColumnSpec(BaseModel):
    """One column selected for a `TableSpec` or `ExpandableTableSpec`, with optional numeric format.

    Columns appear in the order listed. A null cell reads ``—``; a value the
    ``format`` cannot apply to is shown as plain text.

    Since: v1.0.0
    """

    col: str = Field(description="Source-table column to show.")
    label: str = Field(description="Header text for the column.")
    format: str | None = None
    """Python format spec (e.g. ``.2f``) applied to numeric cells."""


class ThresholdBandSpec(BaseModel):
    """One color threshold band (`min` value and `color`) for a `ThresholdStylingSpec`.

    A band covers values from its ``min`` up to the next band's ``min``; the
    order bands are listed in does not matter.

    Since: v1.0.0
    """

    min: float = Field(
        description=(
            "Inclusive lower bound: a value at or above it takes this band's color unless "
            "a band with a higher `min` also matches."
        )
    )
    color: str = Field(description="Cell fill color, any CSS color (e.g. `#c8e6c9`).")


class ThresholdStylingSpec(BaseModel):
    """Column plus threshold bands used to color-style a `TableSpec`'s cells.

    Colors one column's cells by value, e.g. green above a target throughput
    and red below a floor. A value below every band, or not numeric, keeps
    the default fill. For a per-cell mark that the source decides, use
    `HighlightSpec` instead.

    Since: v1.0.0
    """

    column: str = Field(
        description=(
            "Column whose values choose the band. Cells are filled only when it is also "
            "one of the table's shown columns."
        )
    )
    bands: list[ThresholdBandSpec] = Field(
        ...,
        min_length=1,
        description="Bands to match against; the highest `min` the value reaches wins.",
    )


class HighlightSpec(BaseModel):
    """A cell of ``column`` is noteworthy where the row's ``flag`` column is true.

    ``reason`` names a column whose text says why. The frame's source
    computes the flag: core renders it and never judges one.
    Use it rather than `ThresholdStylingSpec` when whether a value is notable
    depends on more than the value itself.

    Since: v1.0.0
    """

    column: str = Field(
        description=(
            "Shown column (one of the table's `columns[].col`) whose cell is marked. A "
            "table allows one highlight per column."
        )
    )
    flag: str = Field(
        description=(
            "Column, computed by the source, that marks the cell where truthy; a null "
            "reads as not flagged."
        )
    )
    reason: str | None = Field(
        None,
        description="Column whose text explains a flagged cell; None for no explanation.",
    )


class TableSpec(_SpecBase):
    """A table over selected columns, with optional threshold-based cell
    coloring (closes followup R3 for the 4.1.5 summary) and highlights.

    One table row per source row, after ``where``. Reports draw it as an HTML
    table and panels as a Plotly table; both read the same cells.

    Since: v1.0.0
    """

    kind: Literal["table"] = Field(
        "table",
        description="Discriminator that selects this spec in the `ChartSpec` union; always `table`.",
    )
    columns: list[TableColumnSpec] = Field(
        ..., min_length=1, description="Columns to show, in order."
    )
    threshold_styling: ThresholdStylingSpec | None = Field(
        None, description="Value-based fill for one column; None for no fill."
    )
    highlights: list[HighlightSpec] = Field(
        default_factory=list,
        description=(
            "Cells to mark from source-computed flags. Each must name a shown column, at most once."
        ),
    )

    @model_validator(mode="after")
    def _highlights_name_shown_columns(self) -> TableSpec:
        shown = {c.col for c in self.columns}
        seen: set[str] = set()
        for highlight in self.highlights:
            if highlight.column not in shown:
                raise ValueError(
                    f"TableSpec({self.title!r}): highlight column {highlight.column!r} "
                    f"is not one of its columns {sorted(shown)}"
                )
            if highlight.column in seen:
                # One flag per cell: a source with two reasons joins them in one.
                raise ValueError(
                    f"TableSpec({self.title!r}): column {highlight.column!r} has two "
                    "highlights; flag it once, with one reason column"
                )
            seen.add(highlight.column)
        return self


class ExpandableTableSpec(_SpecBase):
    """A table whose rows expand to reveal a per-row detail chart.

    Rows come from ``source_key`` grouped by ``row_key_column`` (ascending).
    Each row's expansion renders ``detail`` over its own source, filtered to
    that row's key via ``detail_filter_column``. ``detail`` is a ``CdfSpec``
    (the only current consumer); widen the type when another kind is needed.
    This spec is report-internal: it is rendered by the report layer (a
    summary table plus one detail figure per row), not by ``render_chart``,
    whose contract is one spec to one figure.

    Since: v1.0.0
    """

    kind: Literal["expandable_table"] = Field(
        "expandable_table",
        description="Discriminator that selects this spec in the `ChartSpec` union; always `expandable_table`.",
    )
    columns: list[TableColumnSpec] = Field(
        ...,
        min_length=1,
        description="Summary columns, in order, read from the first source row of each key.",
    )
    row_key_column: str = Field(
        description=(
            "Column of this spec's source whose distinct non-null values, ascending, "
            "make the summary rows."
        )
    )
    detail: CdfSpec = Field(
        description=(
            "Chart a row expands into, bound to its own source; rendered once per row "
            "with that row's filter added to its `where`."
        )
    )
    detail_filter_column: str = Field(
        description=(
            "Column of the detail's source matched against the row's key value, "
            "filtering the detail to that row."
        )
    )


ChartSpec = Annotated[
    CdfSpec
    | HeatmapSpec
    | ScatterSpec
    | GroupedBarSpec
    | LineSpec
    | BarSpec
    | TableSpec
    | ExpandableTableSpec,
    Field(discriminator="kind"),
]
"""Discriminated union of all chart spec types, keyed by `kind`; the declared type of `Chart.chart`.

Since: v1.0.0
"""


_chart_spec_adapter: TypeAdapter[ChartSpec] = TypeAdapter(ChartSpec)


def parse_chart_spec(payload: dict[str, Any]) -> ChartSpec:
    """Validate a dict payload against the ChartSpec discriminated union."""
    return _chart_spec_adapter.validate_python(payload)


class DiffSpec(BaseModel):
    """Declaration of how a plugin's tabular artifact is diffed across two runs.

    The ``fabricgym artifacts diff`` CLI walks each plugin's ``diff_specs``,
    looks up which spec's source table contains the user-requested metric,
    then runs a generic groupby/pivot/delta.

    Since: v1.0.0
    """

    source_key: str = Field(
        description=(
            "Plugin per-trial artifact kind whose table is diffed: a key into the first "
            "trial's `files` in the run manifest."
        )
    )
    group_by: list[str] = Field(
        ...,
        min_length=1,
        description="Columns the metric is aggregated over; each group is one diffed row.",
    )
    label_template: str = Field(
        description=(
            "`str.format`-style template naming each group's row, with braces naming "
            'columns, e.g. `"{src_rank}->{dst_rank}"`.'
        )
    )
    metrics: list[str] | None = None
    """Suggested default metrics. None means any numeric column is diffable."""
    agg: Literal["sum", "mean", "max"] = Field(
        "sum", description="How the metric's values within one group combine."
    )
    extra_groupings: dict[str, str] = Field(default_factory=dict)
    """Optional named additional groupings the user can opt into via
    ``--by-extra <slug>``. Maps a human-friendly slug (e.g. ``"data-size"``)
    to the underlying column name (e.g. ``"Data size (B)"``).

    The slug is what the user types on the CLI; the column is what gets
    appended to ``group_by`` and surfaced in the per-row label.
    """
