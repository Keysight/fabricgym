# tests/unit/reporting/workspace/test_run_tables.py
import json

import pandas as pd
import pyarrow as pa
import pytest

from fabricgym._reporting.workspace.catalog import scan
from fabricgym._reporting.workspace.run_tables import (
    artifact_frames,
    runs_table,
    sql_name,
    timeseries_ddl,
    unify_tables,
)
from tests.unit.reporting.workspace.conftest import finished_run, live_run

pytestmark = pytest.mark.unit


def _ts(extra: bool) -> pd.DataFrame:
    frame = pd.DataFrame(
        {
            "metric": ["rx"],
            "timestamp": [1_700_000_000_000],
            "value": [1.5],
            "node": ["s1"],
            "interface": ["e0"],
        }
    )
    if extra:
        frame["qdisc"], frame["priority"], frame["queue"] = ["q"], ["3"], ["0"]
    return frame


def test_runs_table_columns_and_values(tmp_path):
    finished_run(tmp_path, "2026-10-01T10-00-00", tags={"workload": "w", "fabric": "f", "hosts": 3})
    live_run(tmp_path, "2026-10-02T11-30-00")
    table = runs_table(scan(tmp_path))
    rows = {r["run_id"]: r for r in table.to_pylist()}
    done = rows["2026-10-01T10-00-00"]
    assert done["state"] == "finished"
    assert done["workload"] == "w" and done["fabric"] == "f"
    assert dict(done["tags"])["hosts"] == "3"
    assert done["duration_s"] == 300.0
    live = rows["2026-10-02T11-30-00"]
    assert live["state"] == "live" and live["workload"] is None
    assert live["started"].isoformat() == "2026-10-02T11:30:00+00:00"
    assert table.schema.names[0] == "run_id"


def test_runs_table_fabric_is_the_topology_name_reports_use(tmp_path):
    # A CLI run's tags carry no "fabric" when its topology name doesn't fit the
    # orchestrator's "clos-4h" pattern; reports call the topology name the fabric.
    run_dir = finished_run(tmp_path, "r", tags={"workload": "acme", "fabric": "l"})
    manifest_path = run_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["topology"] = {"name": "l12-gpu-rack", "type": "physical-l2"}
    manifest_path.write_text(json.dumps(manifest))
    (row,) = runs_table(scan(tmp_path)).to_pylist()
    assert row["fabric"] == "l12-gpu-rack"


def test_runs_table_for_no_runs_is_empty_with_the_schema():
    table = runs_table([])
    assert table.num_rows == 0 and "started" in table.schema.names


def test_timeseries_view_tolerates_missing_extra_columns(tmp_path):
    chdb = pytest.importorskip("chdb.session")
    finished_run(tmp_path, "a", timeseries=_ts(extra=True))
    finished_run(tmp_path, "b", timeseries=_ts(extra=False))
    finished_run(tmp_path, "c")
    s = chdb.Session()
    try:
        s.query("SET input_format_parquet_allow_missing_columns = 1")
        s.query("CREATE DATABASE IF NOT EXISTS run")
        for stmt in timeseries_ddl(scan(tmp_path)):
            s.query(stmt)
        out = str(
            s.query("SELECT run_id, qdisc FROM run.timeseries ORDER BY run_id FORMAT CSV")
        ).split()
        assert out == ['"a","q"', '"b",""']
    finally:
        s.close()


def test_timeseries_view_with_no_files_is_empty(tmp_path):
    chdb = pytest.importorskip("chdb.session")
    s = chdb.Session()
    try:
        s.query("CREATE DATABASE IF NOT EXISTS run")
        for stmt in timeseries_ddl([]):
            s.query(stmt)
        assert str(s.query("SELECT count() FROM run.timeseries FORMAT CSV")).strip() == "0"
    finally:
        s.close()


def test_artifact_frames_add_run_and_trial(tmp_path):
    finished_run(
        tmp_path,
        "a",
        artifacts={"t1_qp": pd.DataFrame({"qp": [1, 2]}), "t2_qp": pd.DataFrame({"qp": [3]})},
    )
    (entry,) = scan(tmp_path)
    frames = artifact_frames(entry)
    assert set(frames) == {"qp"}
    rows = frames["qp"].to_pylist()
    assert {(r["run_id"], r["trial"], r["qp"]) for r in rows} == {
        ("a", "t1", 1),
        ("a", "t1", 2),
        ("a", "t2", 3),
    }


def test_unify_reads_conflicting_columns_as_strings_and_nulls_missing():
    a = pa.table({"run_id": ["a"], "x": [1], "y": [1.0]})
    b = pa.table({"run_id": ["b"], "x": ["one"]})
    table, notes = unify_tables([a, b])
    assert table.schema.field("x").type == pa.string()
    assert table.column("y").to_pylist() == [1.0, None]
    assert notes == ["column 'x' has different types across runs; read as String"]


def test_sql_name():
    assert sql_name("keysight.vendor.per_qp-latency") == "keysight_vendor_per_qp_latency"


def test_runs_table_names_a_trials_run_by_its_manifest_run_name(tmp_path):
    # trials.run records a top-level run_name and no descriptive_name; the
    # experiment tag (an experiment's name) must not stand in for it.
    run_dir = finished_run(tmp_path, "r", tags={"workload": "w", "experiment": "an-experiment"})
    manifest_path = run_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["run_name"] = "trial-run-7"
    manifest_path.write_text(json.dumps(manifest))
    (row,) = runs_table(scan(tmp_path)).to_pylist()
    assert row["descriptive_name"] == "trial-run-7"
