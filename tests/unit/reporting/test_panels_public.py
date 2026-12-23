"""Panel discovery, probing, eligibility and evaluation through ``fabricgym.reporting``."""

import logging

import pytest

from fabricgym import reporting
from fabricgym._reporting import panels as panels_mod
from fabricgym.reporting import (
    LineSpec,
    Panel,
    PanelOutcome,
    PanelRegistry,
    ProbeCache,
    Requires,
    RunProbe,
    bucket_seconds,
    compare_frame,
    discover_panels,
    eligible,
    run_panel,
    tabs_for,
)
from fabricgym.runs import open_query_service
from fabricgym.testing import finished_run, write_gauge

pytestmark = pytest.mark.unit

T0_NS = 1_790_000_000 * 10**9
GPU_SQL = """
SELECT run_id, toStartOfInterval(TimeUnix, INTERVAL {bucket:UInt32} SECOND) AS t,
       avg(Value) AS value
FROM otel.otel_metrics_gauge
WHERE MetricName = 'system.gpu.utilization' AND has({run_ids:Array(String)}, run_id)
  AND TimeUnix BETWEEN fromUnixTimestamp64Milli({start_ms:Int64}) AND fromUnixTimestamp64Milli({end_ms:Int64})
GROUP BY run_id, t ORDER BY t
"""


def _gpu(**overrides) -> Panel:
    base = {
        "id": "test.gpu",
        "title": "GPU util",
        "tab": "GPU",
        "sql": GPU_SQL,
        "chart": LineSpec(title="GPU util", x="t", y="value", source_key="panel"),
        "requires": Requires(
            tables=("otel.otel_metrics_gauge",), metrics=("system.gpu.utilization",)
        ),
        "time_column": "t",
    }
    return Panel(**{**base, **overrides})


@pytest.fixture
def service(tmp_path):
    pytest.importorskip("chdb")
    runs = tmp_path / "runs"
    runs.mkdir()
    for rid in ("a", "b"):
        run = finished_run(runs, rid)
        write_gauge(
            run,
            {"system.gpu.utilization": [(T0_NS + i * 10**9, 0.5, {"gpu": "0"}) for i in range(3)]},
        )
    svc = open_query_service(tmp_path, sources=(), roles=())
    yield svc
    svc.close()


class _EP:
    def __init__(self, name, value):
        self.name, self._value = name, value

    def load(self):
        if isinstance(self._value, Exception):
            raise self._value
        return self._value


def test_discover_panels_returns_the_registry_with_core_panels():
    reg = PanelRegistry()
    assert discover_panels(reg) is reg and len(reg.all()) > 0


def test_a_panel_entry_point_that_fails_to_load_is_skipped(monkeypatch, caplog):
    real = list(panels_mod.entry_points(group=panels_mod.PANELS_GROUP))
    core = next(ep for ep in real if ep.name == "core")
    monkeypatch.setattr(
        panels_mod,
        "entry_points",
        lambda group: [core, _EP("bad", ImportError("boom"))],
    )
    reg = PanelRegistry()
    with caplog.at_level(logging.WARNING, logger=panels_mod.logger.name):
        assert discover_panels(reg) is reg
    assert len(reg.all()) > 0
    assert any("bad" in r.getMessage() for r in caplog.records)


def test_eligible_needs_both_tables_and_metrics():
    probe = RunProbe(
        "r", frozenset({"otel.otel_metrics_gauge"}), frozenset({"system.gpu.utilization"}), 0, 1
    )
    assert eligible(_gpu(), probe)
    assert not eligible(_gpu(requires=Requires(metrics=("other",))), probe)


def test_tabs_for_orders_core_then_plugins_then_trailing():
    probe = RunProbe("r", frozenset(), frozenset(), 0, 1)
    panels = [
        _gpu(id="zeta.x", tab="Zeta", requires=Requires()),
        _gpu(id="fabricgym.logs", tab="Logs", requires=Requires()),
        _gpu(id="fabricgym.gpu", tab="GPU", requires=Requires()),
        _gpu(id="alpha.never", tab="Never", requires=Requires(metrics=("absent",))),
    ]
    assert tabs_for(panels, [probe]) == ["GPU", "Zeta", "Logs"]


def test_bucket_seconds_targets_about_300_points():
    assert bucket_seconds(0, 3_000_000) == 10
    assert bucket_seconds(None, None) == 1


def test_probe_cache_run_panel_and_compare_frame_over_a_real_service(service):
    panel = _gpu()
    registry = PanelRegistry()
    registry.register(panel)
    probes = ProbeCache(registry).get(service, service.entries())
    assert set(probes) == {"a", "b"} and all(eligible(panel, p) for p in probes.values())
    ordered = [probes["a"], probes["b"]]

    outcome = run_panel(panel, service, ordered)
    assert isinstance(outcome, PanelOutcome) and outcome.error is None
    assert outcome.frame is not None and set(outcome.frame["run_id"]) == {"a", "b"}

    with pytest.raises(ValueError, match="reserved"):
        run_panel(panel, service, ordered, {"bucket": 5})

    frame, spec = compare_frame(panel, outcome.frame, ordered)
    assert spec.color_by == "run_id" and spec.x == "elapsed_s"
    assert list(frame["run_id"].cat.categories) == ["a", "b"]


def test_internal_helpers_are_not_public():
    for name in ("TRAILING_TABS", "CORE_TAB_ORDER", "probe_runs", "default_panel_registry"):
        assert name not in reporting.__all__


def test_compare_frame_refuses_a_panel_without_a_chart(service):
    import pandas as pd

    no_chart = _gpu(kind="runs_column", tab=None, chart=None)
    with pytest.raises(ValueError, match="chart"):
        compare_frame(no_chart, pd.DataFrame(), [])


def test_run_panel_reports_a_query_error_as_data(service):
    panel = _gpu(
        sql="SELECT nope FROM otel.otel_metrics_gauge WHERE has({run_ids:Array(String)}, run_id)"
    )
    registry = PanelRegistry()
    registry.register(panel)
    probes = list(ProbeCache(registry).get(service, service.entries()).values())
    outcome = run_panel(panel, service, probes)
    assert outcome.frame is None and outcome.error


def test_run_panel_lists_ineligible_runs_as_missing(service):
    panel = _gpu()
    registry = PanelRegistry()
    registry.register(panel)
    probes = ProbeCache(registry).get(service, service.entries())
    bare = RunProbe("bare", frozenset(), frozenset(), None, None)
    outcome = run_panel(panel, service, [probes["a"], bare])
    assert outcome.missing == ("bare",) and outcome.error is None
    assert set(outcome.frame["run_id"]) == {"a"}


def test_registering_a_duplicate_panel_raises_value_error():
    reg = PanelRegistry()
    reg.register(_gpu())
    with pytest.raises(ValueError, match="already registered"):
        reg.register(_gpu())


def test_registering_a_duplicate_report_raises_value_error():
    from fabricgym.reporting import Report, ReportRegistry

    reg = ReportRegistry()
    report = Report(id="dup", title="t", sections=())
    reg.register(report)
    with pytest.raises(ValueError, match="already registered"):
        reg.register(report)


def test_panel_registry_names_are_sorted_and_unknown_id_is_a_key_error():
    reg = PanelRegistry()
    b, a = _gpu(id="test.b"), _gpu(id="test.a")
    reg.register(b)
    reg.register(a)
    assert reg.names() == ["test.a", "test.b"]
    assert reg.all() == [b, a]
    with pytest.raises(KeyError, match="nope"):
        reg.get("nope")
