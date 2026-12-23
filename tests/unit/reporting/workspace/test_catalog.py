# tests/unit/reporting/workspace/test_catalog.py
import json
import os
from pathlib import Path

import pytest

from fabricgym._methodologies.grouping import group_experiments
from fabricgym._methodologies.registry import MethodologyRegistry
from fabricgym._methodologies.values import EXPERIMENT_TAG, METHODOLOGY_TAG
from fabricgym._reporting.workspace import catalog
from fabricgym._reporting.workspace.catalog import scan
from tests.unit.methodologies.demo_methodology import demo_methodology
from tests.unit.reporting.workspace.conftest import (
    T0_NS,
    dead_pid,
    finished_run,
    live_run,
    write_gauge,
)

pytestmark = pytest.mark.unit


def test_states(tmp_path):
    finished_run(tmp_path, "2026-10-01T10-00-00")
    live_run(tmp_path, "2026-10-02T10-00-00")
    stale = live_run(tmp_path, "2026-10-03T10-00-00", pid=dead_pid())
    write_gauge(stale, {"m": [(T0_NS, 1.0, {})]})
    bad = tmp_path / "2026-10-04T10-00-00"
    bad.mkdir()
    (bad / "manifest.json").write_text("{not json")
    by_id = {e.run_id: e for e in scan(tmp_path)}
    assert by_id["2026-10-01T10-00-00"].state == "finished"
    assert by_id["2026-10-01T10-00-00"].manifest["tags"]["workload"] == "demo"
    assert by_id["2026-10-02T10-00-00"].state == "live"
    assert by_id["2026-10-03T10-00-00"].state == "incomplete"
    assert "stale" in by_id["2026-10-03T10-00-00"].reason
    assert by_id["2026-10-04T10-00-00"].state == "incomplete"
    assert "does not parse" in by_id["2026-10-04T10-00-00"].reason


def test_newest_first(tmp_path):
    finished_run(tmp_path, "2026-10-01T10-00-00")
    finished_run(tmp_path, "2026-10-03T10-00-00")
    finished_run(tmp_path, "2026-10-02T10-00-00")
    assert [e.run_id for e in scan(tmp_path)] == [
        "2026-10-03T10-00-00",
        "2026-10-02T10-00-00",
        "2026-10-01T10-00-00",
    ]


def test_non_run_entries_are_skipped(tmp_path):
    finished_run(tmp_path, "2026-10-01T10-00-00")
    (tmp_path / ".id_counter").write_text("7")
    (tmp_path / ".cache").mkdir()
    (tmp_path / "notes.txt").write_text("x")
    (tmp_path / "empty-dir").mkdir()
    (tmp_path / "scratch").mkdir()
    (tmp_path / "scratch" / "file.csv").write_text("a\n1\n")
    assert [e.run_id for e in scan(tmp_path)] == ["2026-10-01T10-00-00"]


def test_otel_only_dir_without_marker_is_incomplete(tmp_path):
    run = tmp_path / "2026-10-05T10-00-00"
    write_gauge(run, {"m": [(T0_NS, 1.0, {})]})
    (entry,) = scan(tmp_path)
    assert entry.state == "incomplete"
    assert entry.reason == "no manifest.json"
    assert entry.queryable


def test_glob_chars_make_a_run_unqueryable(tmp_path):
    finished_run(tmp_path, "exp*1")
    (entry,) = scan(tmp_path)
    assert entry.state == "finished"
    assert not entry.queryable
    assert "glob" in entry.reason


def test_quotes_and_spaces_stay_queryable(tmp_path):
    finished_run(tmp_path, "it's a run")
    (entry,) = scan(tmp_path)
    assert entry.queryable and entry.state == "finished"


def test_fingerprint_changes_when_the_manifest_is_rewritten(tmp_path):
    run = finished_run(tmp_path, "2026-10-01T10-00-00")
    before = scan(tmp_path)[0].fingerprint
    (run / "manifest.json").write_text((run / "manifest.json").read_text() + "\n")

    os.utime(run / "manifest.json", ns=(1, 1))
    assert scan(tmp_path)[0].fingerprint != before


def test_empty_tree(tmp_path):
    assert scan(tmp_path) == []


def test_missing_tree(tmp_path):
    with pytest.raises(FileNotFoundError, match="nope"):
        scan(tmp_path / "nope")


def test_non_object_and_undecodable_manifests_are_incomplete(tmp_path):
    (tmp_path / "2026-10-01T10-00-00").mkdir()
    (tmp_path / "2026-10-01T10-00-00" / "manifest.json").write_text("[1, 2]")
    (tmp_path / "2026-10-02T10-00-00").mkdir()
    (tmp_path / "2026-10-02T10-00-00" / "manifest.json").write_bytes(b"\xff\xfe\x00")
    by_id = {e.run_id: e for e in scan(tmp_path)}
    assert by_id["2026-10-01T10-00-00"].state == "incomplete"
    assert "not a JSON object" in by_id["2026-10-01T10-00-00"].reason
    assert by_id["2026-10-02T10-00-00"].state == "incomplete"
    assert "does not parse" in by_id["2026-10-02T10-00-00"].reason


def test_manifest_vanishing_mid_scan_does_not_raise(tmp_path, monkeypatch):
    run = finished_run(tmp_path, "2026-10-01T10-00-00")
    manifest = run / "manifest.json"

    def valid_then_removed(path):
        path.unlink()
        return True

    monkeypatch.setattr(catalog, "_is_valid_manifest", valid_then_removed)
    (entry,) = scan(tmp_path)
    assert entry.state == "incomplete"
    assert entry.reason == "no manifest.json"
    assert not manifest.exists()


def test_manifest_torn_mid_scan_does_not_raise(tmp_path, monkeypatch):
    finished_run(tmp_path, "2026-10-01T10-00-00")

    def valid_then_torn(path):
        path.write_text("{")
        return True

    monkeypatch.setattr(catalog, "_is_valid_manifest", valid_then_torn)
    (entry,) = scan(tmp_path)
    assert entry.state == "incomplete"
    assert "does not parse" in entry.reason


def test_manifest_stat_failing_does_not_raise(tmp_path, monkeypatch):
    run = finished_run(tmp_path, "2026-10-01T10-00-00")
    (run / "manifest.json").unlink()
    real_exists = Path.exists
    monkeypatch.setattr(
        Path, "exists", lambda self: True if self.name == "manifest.json" else real_exists(self)
    )
    (entry,) = scan(tmp_path)
    assert entry.state == "incomplete"


def test_catalog_lists_pre_rename_manifest(tmp_path):
    # A manifest written before the rename carries a top-level experiment_id and no
    # run_name. Nothing reads it for compatibility, but it is still listed by the scan
    # and, with its tags, still lands in its group.
    run_dir = finished_run(
        tmp_path,
        "2026-10-01T10-00-00",
        tags={
            EXPERIMENT_TAG: "e1",
            METHODOLOGY_TAG: "demo.m",
            "demo.rig": "rig-a",
            "demo.kind": "base",
        },
    )
    manifest = json.loads((run_dir / "manifest.json").read_text())
    manifest["experiment_id"] = "old-name"
    assert "run_name" not in manifest
    (run_dir / "manifest.json").write_text(json.dumps(manifest))

    entries = scan(tmp_path)

    assert [e.run_id for e in entries] == ["2026-10-01T10-00-00"]
    assert entries[0].manifest["experiment_id"] == "old-name"
    registry = MethodologyRegistry()
    registry.register(demo_methodology())
    (group,) = group_experiments(registry, entries, tmp_path)
    assert group.name == "e1"
    assert [m.run_id for m in group.members] == ["2026-10-01T10-00-00"]
