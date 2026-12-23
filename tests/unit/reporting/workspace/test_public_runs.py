"""``fabricgym.runs``: the public seam over the SQL workspace."""

import pandas as pd
import pytest

from fabricgym import reporting, runs
from fabricgym._infrastructure.telemetry.otel.schema import DATA_TABLES
from fabricgym._reporting.workspace import service as service_module
from fabricgym.testing import finished_run

pytestmark = pytest.mark.unit


def _no_discovery(monkeypatch):
    calls = []
    monkeypatch.setattr(service_module, "discover", lambda *a, **k: calls.append(1))
    monkeypatch.setattr(
        "fabricgym._reporting.workspace.workspace.discover", lambda *a, **k: calls.append(1)
    )
    return calls


def _source_tables(svc):
    return [t.name for t in svc.describe() if t.schema == "source"]


def test_runs_reexports_the_workspace_types():
    from fabricgym._reporting.workspace import catalog, query

    assert runs.QueryService is query.QueryService and runs.RunEntry is catalog.RunEntry
    assert runs.OTEL_DATA_TABLES is DATA_TABLES


def test_runs_dir_is_the_runs_child(tmp_path):
    assert runs.runs_dir(tmp_path) == tmp_path / "runs"


def test_open_query_service_lists_and_queries_runs(tmp_path):
    finished_run(runs.runs_dir(tmp_path), "r1")
    svc = runs.open_query_service(tmp_path, sources=(), roles=())
    try:
        assert [e.run_id for e in svc.entries()] == ["r1"]
        assert svc.query("SELECT 1 AS x").table.column("x").to_pylist() == [1]
    finally:
        svc.close()


def test_an_empty_runs_directory_lists_none(tmp_path):
    runs.runs_dir(tmp_path).mkdir()
    svc = runs.open_query_service(tmp_path, sources=(), roles=())
    try:
        assert svc.entries() == []
    finally:
        svc.close()


def test_given_sources_and_roles_skip_discovery(tmp_path, monkeypatch):
    calls = _no_discovery(monkeypatch)
    svc = runs.open_query_service(tmp_path, sources=(), roles=())
    svc.close()
    assert calls == []


def test_given_sources_are_the_only_sources(tmp_path):
    finished_run(runs.runs_dir(tmp_path), "r1", tags={"workload": "demo"})
    spec = reporting.SourceSpec(name="demo.thing", builder=lambda loader: pd.DataFrame({"v": [1]}))
    svc = runs.open_query_service(tmp_path, sources=[spec], roles=())
    try:
        assert _source_tables(svc) == ["demo_thing"]
        assert svc.query("SELECT v FROM source.demo_thing").table.column("v").to_pylist() == [1]
    finally:
        svc.close()
    none = runs.open_query_service(tmp_path, sources=(), roles=())
    try:
        assert _source_tables(none) == []
    finally:
        none.close()


def test_only_one_of_sources_and_roles_given_still_discovers(tmp_path, monkeypatch):
    calls = _no_discovery(monkeypatch)
    svc = runs.open_query_service(tmp_path, sources=(), roles=None)
    svc.close()
    assert calls == [1]


def test_bind_for_display_writes_parameters_in_as_literals():
    sql = "SELECT * FROM t WHERE a = {a:String} AND b IN {b:Array(String)} AND c > {c:UInt32}"
    shown = runs.bind_for_display(sql, {"a": "it's", "b": ["x", "y"], "c": 3})
    assert shown == "SELECT * FROM t WHERE a = 'it\\'s' AND b IN ['x', 'y'] AND c > 3"
    assert runs.bind_for_display("{p:String}", {}) == "{p:String}"


def test_run_name_prefers_the_descriptive_name_tag():
    assert runs.run_name({"tags": {"descriptive_name": "tag"}, "run_name": "top"}) == "tag"
    assert runs.run_name({"tags": {}, "run_name": "top"}) == "top"
    assert runs.run_name({}) is None


def test_query_error_carries_a_kind_not_an_http_status():
    from typing import get_args

    assert get_args(runs.QueryErrorKind) == ("refused", "timeout", "unavailable")
    error = runs.QueryError("no", "timeout")
    assert error.kind == "timeout" and str(error) == "no"
    assert not hasattr(error, "status")


def test_run_entry_carries_the_manifest_path_when_there_is_one(tmp_path):
    run_dir = finished_run(runs.runs_dir(tmp_path), "r1")
    bare = runs.runs_dir(tmp_path) / "r0"
    bare.mkdir()
    (runs.runs_dir(tmp_path) / ".in_progress.r0").write_text("")
    svc = runs.open_query_service(tmp_path, sources=(), roles=())
    try:
        by_id = {e.run_id: e for e in svc.entries()}
    finally:
        svc.close()
    manifest_path = by_id["r1"].manifest_path
    assert manifest_path is not None and manifest_path.parent == run_dir
    assert manifest_path.is_file()
    assert by_id["r0"].manifest_path is None


def test_query_service_offers_no_per_run_table_listing():
    # Eligibility probing uses it internally; no outside consumer needs it.
    assert not hasattr(runs.QueryService, "tables_for")
