import pandas as pd
import pytest

from fabricgym._domain.panels import Panel, Requires
from fabricgym._domain.visualization import LineSpec
from fabricgym._reporting import panels as panels_mod
from fabricgym._reporting.panels import (
    DuplicatePanelError,
    PanelRegistry,
    ProbeCache,
    RunProbe,
    bucket_seconds,
    check_panel,
    compare_frame,
    discover_panels,
    eligible,
    probe_runs,
    run_panel,
    tabs_for,
)
from fabricgym._reporting.roles import RoleRegistry
from fabricgym._reporting.sources import SourceRegistry
from fabricgym._reporting.workspace.query import QueryService
from fabricgym._reporting.workspace.workspace import SqlWorkspace
from tests.unit.reporting.workspace.conftest import (
    T0_NS,
    finished_run,
    live_run,
    write_gauge,
    write_logs,
)

pytestmark = pytest.mark.unit

GPU_SQL = """
SELECT run_id, toStartOfInterval(TimeUnix, INTERVAL {bucket:UInt32} SECOND) AS t,
       Attributes['gpu'] AS gpu, avg(Value) AS value
FROM otel.otel_metrics_gauge
WHERE MetricName = 'system.gpu.utilization' AND has({run_ids:Array(String)}, run_id)
  AND TimeUnix BETWEEN fromUnixTimestamp64Milli({start_ms:Int64}) AND fromUnixTimestamp64Milli({end_ms:Int64})
GROUP BY run_id, t, gpu ORDER BY t
"""


def _gpu(**overrides):
    base = {
        "id": "test.gpu",
        "title": "GPU util",
        "tab": "GPU",
        "sql": GPU_SQL,
        "chart": LineSpec(title="GPU util", x="t", y="value", color_by="gpu", source_key="panel"),
        "requires": Requires(
            tables=("otel.otel_metrics_gauge",), metrics=("system.gpu.utilization",)
        ),
        "time_column": "t",
    }
    return Panel(**{**base, **overrides})


@pytest.fixture
def service(tmp_path):
    pytest.importorskip("chdb")
    svc = QueryService(
        SqlWorkspace(tmp_path, source_registry=SourceRegistry(), role_registry=RoleRegistry())
    )
    yield svc
    svc.close()


def _gpu_run(base, run_id, values, live=False):
    run = live_run(base, run_id) if live else finished_run(base, run_id)
    write_gauge(
        run,
        {
            "system.gpu.utilization": [
                (T0_NS + i * 10**9, v, {"gpu": "0"}) for i, v in enumerate(values)
            ]
        },
    )
    return run


def test_registry_rejects_duplicates_and_keeps_order():
    reg = PanelRegistry()
    a, b = _gpu(id="test.a"), _gpu(id="test.b")
    reg.register(a)
    reg.register(b)
    with pytest.raises(DuplicatePanelError):
        reg.register(_gpu(id="test.a"))
    assert [p.id for p in reg.all()] == ["test.a", "test.b"] and reg.get("test.b") is b


def test_discover_skips_broken_and_wrong_types(monkeypatch):
    class EP:
        def __init__(self, name, value):
            self.name, self._value = name, value

        def load(self):
            if isinstance(self._value, Exception):
                raise self._value
            return self._value

    good = _gpu(id="test.good")
    monkeypatch.setattr(
        panels_mod,
        "entry_points",
        lambda group: [EP("ok", [good]), EP("bad", ImportError("x")), EP("wrong", "not a panel")],
    )
    reg = PanelRegistry()
    discover_panels(reg)
    discover_panels(reg)  # idempotent
    assert [p.id for p in reg.all()] == ["test.good"]


def test_eligibility_and_tab_order():
    probe = RunProbe(
        "r", frozenset({"otel.otel_metrics_gauge"}), frozenset({"system.gpu.utilization"}), 0, 1
    )
    assert eligible(_gpu(), probe)
    assert not eligible(_gpu(requires=Requires(metrics=("other",))), probe)
    panels = [
        _gpu(id="zeta.x", tab="Zeta", requires=Requires()),
        _gpu(id="fabricgym.logs", tab="Logs", requires=Requires()),
        _gpu(id="alpha.y", tab="Alpha", requires=Requires()),
        _gpu(id="fabricgym.cpu", tab="CPU", requires=Requires()),
        _gpu(id="fabricgym.gpu", tab="GPU", requires=Requires()),
        _gpu(id="alpha.never", tab="Never", requires=Requires(metrics=("absent",))),
    ]
    assert tabs_for(panels, [probe]) == ["GPU", "CPU", "Alpha", "Zeta", "Logs"]


def test_bucket_seconds():
    assert bucket_seconds(0, 300_000) == 1
    assert bucket_seconds(0, 3_000_000) == 10
    assert bucket_seconds(None, None) == 1


def test_probe_and_run_panel(tmp_path, service):
    _gpu_run(tmp_path, "a", [0.5, 0.7])
    probes = probe_runs(service, ["a"])
    assert probes["a"].metrics == frozenset({"system.gpu.utilization"})
    assert probes["a"].start_ms == T0_NS // 10**6
    outcome = run_panel(_gpu(), service, list(probes.values()))
    assert outcome.error is None and len(outcome.frame) == 2
    assert outcome.params["run_ids"] == ["a"]


def test_window_falls_back_to_manifest_timing_without_otel(tmp_path, service):
    finished_run(tmp_path, "m")
    probe = probe_runs(service, ["m"])["m"]
    assert (
        probe.metrics == frozenset()
        and probe.start_ms is not None
        and probe.end_ms > probe.start_ms
    )


def test_zero_rows_is_no_data_not_an_error(tmp_path, service):
    _gpu_run(tmp_path, "a", [0.5])
    probes = list(probe_runs(service, ["a"]).values())
    empty = _gpu(
        sql=GPU_SQL.replace("MetricName = 'system.gpu.utilization'", "MetricName = 'none'")
    )
    outcome = run_panel(empty, service, probes)
    assert outcome.error is None and outcome.frame is not None and outcome.frame.empty


def test_sql_error_is_reported_not_raised(tmp_path, service):
    _gpu_run(tmp_path, "a", [0.5])
    probes = list(probe_runs(service, ["a"]).values())
    outcome = run_panel(_gpu(sql="SELECT nope FROM otel.otel_metrics_gauge"), service, probes)
    assert outcome.frame is None and "nope" in outcome.error


def test_compare_bucket_follows_the_longest_run_not_the_gap(tmp_path, service):
    _gpu_run(tmp_path, "a", [0.5] * 600)
    b = finished_run(tmp_path, "b")
    day = 86_400 * 10**9
    write_gauge(
        b,
        {
            "system.gpu.utilization": [
                (T0_NS + day + i * 10**9, 0.7, {"gpu": "0"}) for i in range(600)
            ]
        },
    )
    probes = list(probe_runs(service, ["a", "b"]).values())
    outcome = run_panel(_gpu(), service, probes)
    assert outcome.params["bucket"] == 2  # 599 s span / 300 points, not a day / 300
    assert outcome.frame.groupby("run_id").size().min() >= 250


def test_compare_draws_one_averaged_line_per_run_on_elapsed_time():
    frame = pd.DataFrame(
        {
            "run_id": ["a", "a", "b"],
            "t": pd.to_datetime([1_000_000, 1_000_000, 5_000_000], unit="ms", utc=True),
            "gpu": ["0", "1", "0"],
            "value": [1.0, 3.0, 2.0],
        }
    )
    probes = [
        RunProbe("a", frozenset(), frozenset(), 1_000_000, 0),
        RunProbe("b", frozenset(), frozenset(), 4_000_000, 0),
    ]
    df, spec = compare_frame(_gpu(), frame, probes)
    assert list(df["run_id"]) == ["a", "b"]
    assert list(df["value"]) == [2.0, 2.0]  # gpu 0 and 1 of run a averaged
    assert list(df["elapsed_s"]) == [0.0, 1000.0]
    assert spec.x == "elapsed_s" and spec.color_by == "run_id"


def test_probe_cache_reuses_finished_runs_only(tmp_path, service, monkeypatch):
    _gpu_run(tmp_path, "f", [0.5])
    _gpu_run(tmp_path, "l", [0.5], live=True)
    calls = []
    real = panels_mod.probe_runs
    monkeypatch.setattr(
        panels_mod,
        "probe_runs",
        lambda svc, ids, **kw: calls.append(sorted(ids)) or real(svc, ids, **kw),
    )
    cache = ProbeCache()
    entries = service.entries()
    cache.get(service, entries)
    cache.get(service, entries)
    assert calls == [["f", "l"], ["l"]]


def test_check_panel_finds_misspelt_columns(tmp_path):
    pytest.importorskip("chdb")
    _gpu_run(tmp_path, "a", [0.5])
    assert check_panel(_gpu(), tmp_path) == []
    bad = _gpu(chart=LineSpec(title="x", x="t", y="valu", source_key="panel"))
    (problem,) = check_panel(bad, tmp_path)
    assert "valu" in problem


def test_live_run_without_metrics_is_no_data_and_missing(tmp_path, service):
    live_run(tmp_path, "L")
    probes = list(probe_runs(service, ["L"]).values())
    outcome = run_panel(_gpu(), service, probes)
    assert outcome.frame is not None and outcome.frame.empty
    assert outcome.error is None and outcome.missing == ("L",)


def test_live_run_with_logs_only_has_a_forward_window(tmp_path, service):
    run = live_run(tmp_path, "L")
    write_logs(run, [(T0_NS, "INFO", "hello")])
    probe = probe_runs(service, ["L"])["L"]
    assert probe.metrics == frozenset() and probe.start_ms == T0_NS // 10**6
    assert probe.end_ms >= probe.start_ms
    logs = _gpu(
        id="test.logs",
        requires=Requires(tables=("otel.otel_logs",)),
        sql="SELECT run_id, Body FROM otel.otel_logs WHERE has({run_ids:Array(String)}, run_id) "
        "AND Timestamp BETWEEN fromUnixTimestamp64Milli({start_ms:Int64}) "
        "AND fromUnixTimestamp64Milli({end_ms:Int64})",
    )
    outcome = run_panel(logs, service, [probe])
    assert outcome.error is None and len(outcome.frame) == 1
    assert outcome.params["end_ms"] >= outcome.params["start_ms"] > 0


def test_window_covers_logs_after_the_last_metric(tmp_path, service):
    run = _gpu_run(tmp_path, "a", [0.5, 0.6])
    write_logs(run, [(T0_NS + 60 * 10**9, "INFO", "late")])
    probe = probe_runs(service, ["a"])["a"]
    assert probe.start_ms == T0_NS // 10**6
    assert probe.end_ms == (T0_NS + 60 * 10**9) // 10**6


def test_a_panel_needing_a_source_table_is_eligible_on_a_cold_probe(tmp_path):
    from fabricgym._reporting.panels import table_needs
    from fabricgym._reporting.sources import SourceSpec

    finished_run(tmp_path, "a", tags={"workload": "demo"})
    sources = SourceRegistry()
    sources.register(SourceSpec(name="demo.thing", builder=lambda loader: pd.DataFrame({"v": [1]})))
    service = QueryService(
        SqlWorkspace(tmp_path, source_registry=sources, role_registry=RoleRegistry())
    )
    panel = _gpu(requires=Requires(tables=("source.demo_thing",)))
    try:
        assert table_needs([_gpu()]) == frozenset()
        needs = table_needs([panel])
        assert needs == {"source.demo_thing"}
        assert not eligible(panel, probe_runs(service, ["a"])["a"])
        assert eligible(panel, probe_runs(service, ["a"], needs=needs)["a"])
        registry = PanelRegistry()
        registry.register(panel)
        probe = ProbeCache(registry).get(service, service.entries(["a"]))["a"]
        assert eligible(panel, probe)
    finally:
        service.close()
