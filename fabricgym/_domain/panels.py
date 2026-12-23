"""Panels: a parameterised SQL query plus a chart spec
(docs/site/contributing/design/runs-workspace.md#panels). Plugins publish them through the
``fabricgym.panels`` entry-point group; core renders them."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from fabricgym._domain.visualization import ChartSpec


class Requires(BaseModel):
    """What a run must hold for the panel to apply: qualified table names
    (``otel.otel_logs``) and metric names (``system.gpu.utilization``).

    Eligibility is decided from a run's data, not its workload tag: a panel
    appears for a run only when every listed table and every listed metric
    name is present in it. Both empty (the default) means the panel applies
    to every run. Naming a ``source.*`` or ``role.*`` table also tells the
    viewer to build that lazy table when it probes a run.

    Since: v1.0.0
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    tables: tuple[str, ...] = Field(
        (),
        description=(
            "Qualified table names (`schema.table`, e.g. `otel.otel_metrics_gauge` or "
            "`source.<name>`) the run must have. All must be present."
        ),
    )
    metrics: tuple[str, ...] = Field(
        (),
        description=(
            "OpenTelemetry metric names (the `MetricName` of any `otel.otel_metrics_*` "
            "table) the run must have recorded. All must be present."
        ),
    )


class Panel(BaseModel):
    """A panel a plugin publishes through the `fabricgym.panels` entry-point group.

    A panel is a parameterised SQL query plus how to show its result. The
    viewer runs the query over the selected runs that meet `requires`,
    binding four typed parameters, never interpolated: `{run_ids:Array(String)}`,
    `{start_ms:Int64}` and `{end_ms:Int64}` (the runs' data window, epoch
    milliseconds) and `{bucket:UInt32}` (seconds per time bucket, sized for
    about 300 points over the longest run).

    There are two kinds. A `chart` panel draws its result on a run-page tab
    and needs `tab` and a `chart` bound with `source_key="panel"`, meaning its
    own query result. A `runs_column` panel adds a column to the runs list:
    it has neither `tab` nor `chart`, and its query returns `run_id` and
    `value`. Validation refuses any other combination, and an `id` not
    qualified as `publisher.stem`. A panel is computed on view and never
    saved with a run; use a report for output that should be. Test a panel
    with [check_panel][] against a fixture results tree.

    Example:
        from fabricgym.reporting import LineSpec, Panel, Requires

        PANEL = Panel(
            id="example.gpu_util",
            title="GPU utilization",
            tab="GPU",
            sql='''
                SELECT run_id,
                       toStartOfInterval(TimeUnix, INTERVAL {bucket:UInt32} SECOND) AS t,
                       avg(Value) AS value
                FROM otel.otel_metrics_gauge
                WHERE MetricName = 'system.gpu.utilization'
                  AND has({run_ids:Array(String)}, run_id)
                GROUP BY run_id, t ORDER BY t
            ''',
            chart=LineSpec(title="GPU utilization", x="t", y="value", source_key="panel"),
            requires=Requires(
                tables=("otel.otel_metrics_gauge",), metrics=("system.gpu.utilization",)
            ),
            time_column="t",
        )

    Since: v1.0.0
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(
        description=(
            "Registry key, qualified as `publisher.stem` (must contain a dot). The part "
            "before the first dot orders plugin tabs by publisher. Unique across installed "
            "panels; a duplicate is logged and skipped at discovery."
        )
    )
    title: str = Field(
        description=(
            "Card heading for a `chart` panel; column header in the runs list for a "
            "`runs_column` panel."
        )
    )
    sql: str = Field(
        description=(
            "ClickHouse SQL run by the workspace's query service. It reads the bound "
            "parameters `{run_ids:Array(String)}`, `{start_ms:Int64}`, `{end_ms:Int64}` "
            "and `{bucket:UInt32}` and should return a `run_id` column."
        )
    )
    kind: Literal["chart", "runs_column"] = Field(
        "chart",
        description=(
            "`chart`: drawn with `chart` on the run-page tab `tab`. `runs_column`: one "
            "value per run in the runs list, read from the result's `run_id` and `value` "
            "columns."
        ),
    )
    tab: str | None = Field(
        None,
        description=(
            "Run-page tab label the chart appears on; required for a `chart` panel, None "
            "for a `runs_column` one. Panels with the same label share a tab, which is "
            "shown only when one of them is eligible for the run."
        ),
    )
    chart: ChartSpec | None = Field(
        None,
        description=(
            'How to draw the query result; its binding must be `source_key="panel"`. '
            "Required for a `chart` panel, None for a `runs_column` one."
        ),
    )
    requires: Requires = Field(
        Requires(),
        description="Tables and metric names a run must have for the panel to apply to it.",
    )
    time_column: str | None = Field(
        None,
        description=(
            "Result column holding the time bucket. The compare page rebases it to "
            "seconds since each run's start and averages each run's series per bucket "
            "into one line. None: the compare page draws the result as returned."
        ),
    )

    @model_validator(mode="after")
    def _check(self) -> Panel:
        if "." not in self.id:
            raise ValueError(f"panel id {self.id!r} must be qualified as publisher.stem")
        if self.kind == "chart":
            if self.tab is None or self.chart is None:
                raise ValueError("a chart panel needs tab and chart")
            if self.chart.source_key != "panel":
                raise ValueError('a panel chart binds its own query: set source_key="panel"')
        elif self.tab is not None or self.chart is not None:
            raise ValueError("a runs_column panel has no tab or chart")
        return self
