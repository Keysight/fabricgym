import pytest

from fabricgym._reporting.panels import PanelRegistry, check_panel, discover_panels
from fabricgym._reporting.panels_core import PANELS
from tests.unit.reporting.workspace.conftest import (
    T0_NS,
    finished_run,
    write_gauge,
    write_logs,
    write_spans,
)

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def fixture_tree(tmp_path_factory):
    base = tmp_path_factory.mktemp("core-panels")
    run = finished_run(base, "2026-10-01T10-00-00")
    metrics = sorted({m for p in PANELS for m in p.requires.metrics})
    attrs = {"gpu": "0", "device": "mlx5_0", "pid": "42"}
    points = {m: [(T0_NS + i * 10**9, float(i), attrs) for i in range(3)] for m in metrics}
    write_gauge(run, points, compact=False)
    write_logs(run, [(T0_NS, "INFO", "hello <b>world</b>")])
    write_spans(run, [(T0_NS, T0_NS + 5 * 10**6, "inject", "OK")])
    return base


def test_ids_are_core_and_unique():
    ids = [p.id for p in PANELS]
    assert len(ids) == len(set(ids)) and all(i.startswith("fabricgym.") for i in ids)
    assert {p.tab for p in PANELS} == {"GPU", "RDMA", "QP", "NVLink", "CPU", "Logs", "Traces"}


def test_counter_rate_is_per_second_and_clamps_resets(tmp_path):
    pytest.importorskip("chdb")
    from fabricgym._reporting.panels import probe_runs, run_panel
    from fabricgym._reporting.roles import RoleRegistry
    from fabricgym._reporting.sources import SourceRegistry
    from fabricgym._reporting.workspace.query import QueryService
    from fabricgym._reporting.workspace.workspace import SqlWorkspace

    run = finished_run(tmp_path, "r")
    # Cumulative counter sampled 2 s apart: +10/s, then a reset to 0, then +5/s.
    # A log 400 s in widens the window so the bucket is 2 s, not 1 s; a raw
    # delta (no division by elapsed seconds) would give 20/20/0/10.
    values = [0, 20, 40, 0, 10]
    write_logs(run, [(T0_NS + 400 * 10**9, "INFO", "end")])
    write_gauge(
        run,
        {
            "system.infiniband.port_rcv_errors": [
                (T0_NS + 2 * i * 10**9, float(v), {"device": "mlx5_0"})
                for i, v in enumerate(values)
            ]
        },
    )
    panel = next(p for p in PANELS if p.id == "fabricgym.ib_rcv_errors_rate")
    svc = QueryService(
        SqlWorkspace(tmp_path, source_registry=SourceRegistry(), role_registry=RoleRegistry())
    )
    try:
        outcome = run_panel(panel, svc, list(probe_runs(svc, ["r"]).values()))
    finally:
        svc.close()
    assert outcome.error is None
    assert list(outcome.frame["value"]) == [10.0, 10.0, 0.0, 5.0]


@pytest.mark.parametrize("panel", PANELS, ids=lambda p: p.id)
def test_every_core_panel_conforms(panel, fixture_tree):
    pytest.importorskip("chdb")
    assert check_panel(panel, fixture_tree) == []


def test_published_through_the_entry_point():
    reg = PanelRegistry()
    discover_panels(reg)
    assert {p.id for p in PANELS} <= {p.id for p in reg.all()}


def _service(base):
    from fabricgym._reporting.roles import RoleRegistry
    from fabricgym._reporting.sources import SourceRegistry
    from fabricgym._reporting.workspace.query import QueryService
    from fabricgym._reporting.workspace.workspace import SqlWorkspace

    return QueryService(
        SqlWorkspace(base, source_registry=SourceRegistry(), role_registry=RoleRegistry())
    )


def _logs_run(tmp_path):
    run = finished_run(tmp_path, "r")
    write_logs(
        run,
        [
            (T0_NS, "INFO", "a <b>bold</b>"),
            (T0_NS + 10**9, "ERROR", "boom"),
            (T0_NS + 2 * 10**9, "INFO", "c"),
        ],
    )


def _logs(tmp_path, **kwargs):
    from fabricgym._reporting.panels import probe_runs, run_panel
    from fabricgym._reporting.panels_core import LOGS

    svc = _service(tmp_path)
    try:
        return run_panel(LOGS, svc, list(probe_runs(svc, ["r"]).values()), **kwargs)
    finally:
        svc.close()


def test_logs_without_severity_returns_all_newest_first(tmp_path):
    pytest.importorskip("chdb")
    _logs_run(tmp_path)
    outcome = _logs(tmp_path)
    assert outcome.error is None
    assert list(outcome.frame["body"]) == ["c", "boom", "a <b>bold</b>"]


def test_logs_severity_filter(tmp_path):
    pytest.importorskip("chdb")
    _logs_run(tmp_path)
    outcome = _logs(tmp_path, params={"severity": "ERROR"})
    assert outcome.error is None
    assert list(outcome.frame["severity"]) == ["ERROR"]


@pytest.mark.parametrize("key", ["run_ids", "start_ms", "end_ms", "bucket"])
def test_run_panel_rejects_reserved_param(tmp_path, key):
    pytest.importorskip("chdb")
    _logs_run(tmp_path)
    with pytest.raises(ValueError, match=key):
        _logs(tmp_path, params={key: "x"})


def test_traces_panel_only_for_runs_with_spans(tmp_path):
    pytest.importorskip("chdb")
    from fabricgym._reporting.panels import probe_runs, run_panel, tabs_for
    from fabricgym._reporting.panels_core import TRACES

    with_spans = finished_run(tmp_path, "s")
    write_spans(with_spans, [(T0_NS, T0_NS + 5 * 10**6, "inject", "OK")])
    finished_run(tmp_path, "n")
    svc = _service(tmp_path)
    try:
        probes = probe_runs(svc, ["s", "n"])
        assert tabs_for(PANELS, [probes["s"]]) == ["Traces"]
        assert tabs_for(PANELS, [probes["n"]]) == []
        outcome = run_panel(TRACES, svc, [probes["s"]])
    finally:
        svc.close()
    assert outcome.error is None
    row = outcome.frame.iloc[0]
    assert (row["service"], row["span"], row["duration_ms"], row["status"]) == (
        "svc",
        "inject",
        5.0,
        "Ok",
    )
