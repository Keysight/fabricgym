# Panels Seam

A panel is a chart on a run page, or a column in a runs list: a
parameterised SQL query plus how to show the result. Panels are consumed by
viewers. Core ships panels for OpenTelemetry semantic-convention metrics
(the GPU, RDMA, QP, NVLink and CPU tabs) and logs; a plugin publishes
panels for metrics only it knows the meaning of. You publish a
[Panel][fabricgym.reporting.Panel].

A panel is computed when someone looks at it and is never saved with a
run. For output that should be kept with the results, write a
[report](reports.md).

## What core calls, and when

A panel holds no code, only SQL and a chart spec. A viewer runs it:

1. **Eligibility.** For each run, one probe lists the tables and metric
   names the run has. A panel appears only for runs that hold every table
   and every metric name in its `requires`. Eligibility is decided by data,
   not by the run's workload tag, so a live run whose manifest is not
   written yet still gets its tabs, and any workload that emits your
   metric names gets your panel. A tab with no eligible panel is hidden.
2. **The query.** The SQL runs over the SQL workspace (`otel.*`, `run.*`,
   `source.*` and `role.*` tables, each with `run_id` first), with four
   typed parameters bound, never interpolated:

   ::: defs
   `{run_ids:Array(String)}`
   : The runs on view: one on a run page, several when comparing.

   `{start_ms:Int64}`, `{end_ms:Int64}`
   : The runs' data window, in epoch milliseconds.

   `{bucket:UInt32}`
   : Seconds per time bucket, sized for about 300 points over the longest
     run.
   :::

3. **The chart.** A `chart` panel draws its result with its chart spec,
   bound with `source_key="panel"` (its own query result), on the run-page
   tab named by `tab`. When comparing runs, `time_column` is rebased to seconds
   since each run's start and each run is drawn as one line. A
   `runs_column` panel has no tab or chart; its query returns `run_id` and
   `value`, one row per run.

A panel that errors, times out or returns the wrong columns renders an
error card naming the cause; the rest of the page renders.

## A minimal panel

The pingmesh workload exports a gauge, `acme.pingmesh.loss_ratio`, with the
host pair as an attribute. One panel draws it over time on a **Pingmesh**
tab; another adds the worst loss to the runs list:

```python {caption="acme_pingmesh/panels.py"}
from fabricgym import reporting

_METRIC = "acme.pingmesh.loss_ratio"

PROBE_LOSS = reporting.Panel(
    id="acme.probe_loss",
    title="Probe loss",
    tab="Pingmesh",
    sql=f"""
        SELECT run_id,
               toStartOfInterval(TimeUnix, INTERVAL {{bucket:UInt32}} SECOND) AS t,
               Attributes['pair'] AS pair,
               avg(Value) AS value
        FROM otel.otel_metrics_gauge
        WHERE MetricName = '{_METRIC}'
          AND has({{run_ids:Array(String)}}, run_id)
          AND TimeUnix BETWEEN fromUnixTimestamp64Milli({{start_ms:Int64}})
                           AND fromUnixTimestamp64Milli({{end_ms:Int64}})
        GROUP BY run_id, t, pair ORDER BY t
    """,
    chart=reporting.LineSpec(
        title="Probe loss", x="t", y="value", color_by="pair",
        source_key="panel", y_axis="loss ratio",
    ),
    requires=reporting.Requires(tables=("otel.otel_metrics_gauge",), metrics=(_METRIC,)),
    time_column="t",
)

WORST_LOSS = reporting.Panel(
    id="acme.worst_loss",
    title="Worst loss",
    kind="runs_column",
    sql=f"""
        SELECT run_id, max(Value) AS value
        FROM otel.otel_metrics_gauge
        WHERE MetricName = '{_METRIC}' AND has({{run_ids:Array(String)}}, run_id)
        GROUP BY run_id
    """,
    requires=reporting.Requires(tables=("otel.otel_metrics_gauge",), metrics=(_METRIC,)),
)

PANELS = [PROBE_LOSS, WORST_LOSS]
```

The SQL is an f-string only to share the metric name, which is why the
parameters' braces are doubled. Validation refuses an `id` that is not
`publisher.stem`, a `chart` panel without `tab` and `chart`, a chart bound
to anything but `source_key="panel"`, and a `runs_column` panel with a tab
or chart. Panels with the same `tab` share it; plugin tabs sort by
publisher (the part of the id before the first dot), then by the order the
publisher registers them.

To show a plugin's own table rather than telemetry, name it in `requires`
(`source.acme_pingmesh_latency`, say) and query it: the viewer builds
that source for a run when it probes it.

## Register it

```toml {caption="pyproject.toml"}
[project.entry-points."fabricgym.panels"]
pingmesh = "acme_pingmesh.panels:PANELS"
```

The value is a `Panel`, or a list of them. Ids are unique across installed
panels; a duplicate is logged and skipped.

## Test it

[check_panel][fabricgym.reporting.check_panel] runs a panel the way a
viewer does, over a fixture results tree, and returns its problems: no
eligible run, a query error, an empty result, missing columns or a chart
that fails to render. `fabricgym.testing` writes the fixture:
[finished_run][fabricgym.testing.finished_run] a committed run, and
[write_gauge][fabricgym.testing.write_gauge] its gauge datapoints in the
same tables a run's telemetry collection writes.

```python
from pathlib import Path

from fabricgym import testing


def write_fixture(results):
    run = testing.finished_run(results, "run-1", tags={"workload": "pingmesh"})
    points = [
        (testing.T0_NS + i * 1_000_000_000, 0.001 * i, {"pair": pair})
        for i in range(10)
        for pair in ("h1-h2", "h1-h3")
    ]
    testing.write_gauge(run, {_METRIC: points}, compact=True)


def test_panels_render(tmp_path):
    write_fixture(tmp_path)
    for panel in PANELS:
        assert reporting.check_panel(panel, tmp_path) == [], panel.id


def test_a_run_without_the_metric_is_not_eligible(tmp_path):
    testing.write_gauge(
        testing.finished_run(tmp_path, "run-2"),
        {"system.cpu.utilization": [(testing.T0_NS, 0.5, {})]},
        compact=True,
    )
    (problem,) = reporting.check_panel(PROBE_LOSS, tmp_path)
    assert "no fixture run meets requires" in problem


for name, test in [("a", test_panels_render), ("b", test_a_run_without_the_metric_is_not_eligible)]:
    Path(name).mkdir()
    test(Path(name))
```

`write_gauge` adds a part per call; pass `compact=True` only on the run's
last write, since it compacts every telemetry table in the run. To fix a
fixture from a real run instead, copy the run's collector spool and load it
with `testing.write_spool`.

## See also

- The [Requires][fabricgym.reporting.Requires] and
  [LineSpec][fabricgym.reporting.LineSpec] reference.
- [Working with Results](../guides/results.md), for the viewers FabricGym
  itself ships.
