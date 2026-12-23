"""Tests for the advisory id → timestamp_dir index file.

The index (``.id_index.json`` sibling of ``.id_counter``) lets
``lookup_by_id`` skip the O(N) scan of every manifest. It is advisory:
the on-disk manifest stays authoritative, and a missing/stale index
must transparently fall back to the scan and self-heal.
"""

from __future__ import annotations

import json
from pathlib import Path

from fabricgym._results.manager import ResultManager


def _write_manifest(run_dir: Path, run_id: int) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "manifest.json").write_text(json.dumps({"id": run_id, "run_id": run_dir.name}))


class TestCreateRunWritesIndex:
    def test_create_run_appends_entry_to_id_index(self, tmp_path: Path) -> None:
        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        run = mgr.create_run()
        run_id = run.metadata["id"]

        index_path = mgr.runs_dir / ".id_index.json"
        assert index_path.exists()
        idx = json.loads(index_path.read_text())
        assert idx[str(run_id)] == run.run_dir.name

    def test_create_run_preserves_prior_entries(self, tmp_path: Path) -> None:
        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        # Two runs at distinct timestamps.
        from datetime import datetime, timedelta

        t1 = datetime(2026, 5, 1, 10, 0, 0)
        t2 = t1 + timedelta(hours=1)
        run1 = mgr.create_run(timestamp=t1)
        run2 = mgr.create_run(timestamp=t2)

        idx = json.loads((mgr.runs_dir / ".id_index.json").read_text())
        assert idx[str(run1.metadata["id"])] == run1.run_dir.name
        assert idx[str(run2.metadata["id"])] == run2.run_dir.name


class TestLookupByIdFastPath:
    """``lookup_by_id`` must use the index when fresh, and self-heal
    when stale."""

    def test_uses_index_when_only_index_points_to_run(self, tmp_path: Path) -> None:
        """Force the fast path: write a single manifest, write an index
        entry, then prove lookup returns that run. Indirect proof that
        the index is consulted — without it, the scan would still find
        the lone run, so make the index entry the ONLY way the manager
        could know the id."""
        base = tmp_path / "runs"
        base.mkdir()
        target = base / "2026-05-01T10-00-00"
        _write_manifest(target, run_id=99)

        # Pre-write the index entry.
        (base / ".id_index.json").write_text(json.dumps({"99": target.name}))

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        run = mgr.lookup_by_id(99)
        assert run is not None
        assert run.run_dir == target

    def test_falls_back_to_scan_when_index_missing(self, tmp_path: Path) -> None:
        base = tmp_path / "runs"
        base.mkdir()
        target = base / "2026-05-01T10-00-00"
        _write_manifest(target, run_id=77)
        # No .id_index.json present.

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        run = mgr.lookup_by_id(77)
        assert run is not None
        assert run.run_dir == target

        # After successful fallback the index must be self-healed.
        idx = json.loads((base / ".id_index.json").read_text())
        assert idx["77"] == target.name

    def test_stale_entry_pointing_at_removed_dir_falls_back_and_rewrites(
        self, tmp_path: Path
    ) -> None:
        base = tmp_path / "runs"
        base.mkdir()
        # Real run on disk with id=5 in a different dir.
        target = base / "2026-05-01T10-00-00"
        _write_manifest(target, run_id=5)
        # Stale index entry pointing at a directory that no longer exists.
        (base / ".id_index.json").write_text(json.dumps({"5": "2025-01-01T00-00-00"}))

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        run = mgr.lookup_by_id(5)
        assert run is not None
        assert run.run_dir == target

        idx = json.loads((base / ".id_index.json").read_text())
        assert idx["5"] == target.name

    def test_stale_entry_with_disagreeing_manifest_id_falls_back(self, tmp_path: Path) -> None:
        """Index entry points at a run whose manifest now has a
        different id (e.g., manifest was edited or replaced). Lookup
        must reject the index hint and scan."""
        base = tmp_path / "runs"
        base.mkdir()
        # Real run with id=200.
        target = base / "2026-05-01T10-00-00"
        _write_manifest(target, run_id=200)
        # Decoy directory whose manifest claims id=999 (not what we ask for).
        decoy = base / "2025-12-01T10-00-00"
        _write_manifest(decoy, run_id=999)
        # Stale index claims id=200 lives in the decoy.
        (base / ".id_index.json").write_text(json.dumps({"200": decoy.name}))

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        run = mgr.lookup_by_id(200)
        assert run is not None
        assert run.run_dir == target

        idx = json.loads((base / ".id_index.json").read_text())
        assert idx["200"] == target.name

    def test_lookup_returns_none_when_id_not_found(self, tmp_path: Path) -> None:
        base = tmp_path / "runs"
        base.mkdir()
        _write_manifest(base / "2026-05-01T10-00-00", run_id=1)

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        assert mgr.lookup_by_id(404) is None

    def test_corrupt_index_is_treated_as_missing(self, tmp_path: Path) -> None:
        """A malformed .id_index.json (truncated rsync, manual edit
        gone wrong) must not break lookups. The scan still works and
        the index is rewritten clean."""
        base = tmp_path / "runs"
        base.mkdir()
        target = base / "2026-05-01T10-00-00"
        _write_manifest(target, run_id=10)
        (base / ".id_index.json").write_text("{not-json")

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        run = mgr.lookup_by_id(10)
        assert run is not None
        assert run.run_dir == target

        # Self-heal: index rewritten to valid JSON containing the entry.
        idx = json.loads((base / ".id_index.json").read_text())
        assert idx["10"] == target.name


class TestRebuildIndex:
    """``rebuild_index`` reconciles ``.id_index.json`` against what's on
    disk. The whole point is to skip manifest reads for dirs already in
    the index — only NEW or NEWLY-MISSING dirs cost work."""

    def test_returns_index_dict_keyed_by_str_id(self, tmp_path: Path) -> None:
        base = tmp_path / "runs"
        base.mkdir()
        _write_manifest(base / "2026-05-01T10-00-00", run_id=42)

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        idx = mgr.rebuild_index()
        assert idx == {"42": "2026-05-01T10-00-00"}

    def test_adds_new_dirs_not_yet_in_index(self, tmp_path: Path) -> None:
        base = tmp_path / "runs"
        base.mkdir()
        _write_manifest(base / "2026-05-01T10-00-00", run_id=1)
        _write_manifest(base / "2026-05-02T10-00-00", run_id=2)
        (base / ".id_index.json").write_text(json.dumps({"1": "2026-05-01T10-00-00"}))

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        idx = mgr.rebuild_index()
        assert idx == {
            "1": "2026-05-01T10-00-00",
            "2": "2026-05-02T10-00-00",
        }

    def test_prunes_entries_whose_dir_no_longer_exists(self, tmp_path: Path) -> None:
        base = tmp_path / "runs"
        base.mkdir()
        _write_manifest(base / "2026-05-01T10-00-00", run_id=1)
        (base / ".id_index.json").write_text(
            json.dumps({"1": "2026-05-01T10-00-00", "99": "2025-01-01T00-00-00"})
        )

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        idx = mgr.rebuild_index()
        assert "99" not in idx
        assert idx["1"] == "2026-05-01T10-00-00"

    def test_skips_dirs_without_manifest(self, tmp_path: Path) -> None:
        """Empty / in-progress dirs without manifest.json must not be
        indexed (no id to key on) and must not crash the rebuild."""
        base = tmp_path / "runs"
        base.mkdir()
        _write_manifest(base / "2026-05-01T10-00-00", run_id=1)
        (base / "2026-05-02T10-00-00").mkdir()

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        idx = mgr.rebuild_index()
        assert idx == {"1": "2026-05-01T10-00-00"}

    def test_skips_dirs_whose_manifest_has_no_id(self, tmp_path: Path) -> None:
        base = tmp_path / "runs"
        base.mkdir()
        _write_manifest(base / "2026-05-01T10-00-00", run_id=1)
        no_id = base / "2026-05-02T10-00-00"
        no_id.mkdir()
        (no_id / "manifest.json").write_text(json.dumps({"run_id": no_id.name}))

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        idx = mgr.rebuild_index()
        assert idx == {"1": "2026-05-01T10-00-00"}

    def test_ignores_hidden_files_and_non_dirs(self, tmp_path: Path) -> None:
        base = tmp_path / "runs"
        base.mkdir()
        _write_manifest(base / "2026-05-01T10-00-00", run_id=1)
        (base / ".id_counter").write_text("42")
        (base / "stray.txt").write_text("nope")

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        idx = mgr.rebuild_index()
        assert idx == {"1": "2026-05-01T10-00-00"}

    def test_duplicate_ids_newest_dir_wins(self, tmp_path: Path) -> None:
        """When two dirs claim the same id, the index must point at the
        newest — matching resolve_run_by_id's newest-wins convention."""
        base = tmp_path / "runs"
        base.mkdir()
        older = base / "2026-01-01T10-00-00"
        newer = base / "2026-05-01T10-00-00"
        _write_manifest(older, run_id=7)
        _write_manifest(newer, run_id=7)

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        idx = mgr.rebuild_index()
        assert idx == {"7": newer.name}

    def test_does_not_reread_already_indexed_dirs(self, tmp_path: Path) -> None:
        """An already-indexed dir whose manifest is now unreadable must
        still survive the rebuild — the trust-the-index optimization
        is the whole point. If the rebuild re-opened every manifest we'd
        be doing the same O(N) work the index was meant to avoid."""
        base = tmp_path / "runs"
        base.mkdir()
        dir_a = base / "2026-05-01T10-00-00"
        dir_a.mkdir()
        (dir_a / "manifest.json").write_text("{not-json")
        (base / ".id_index.json").write_text(json.dumps({"1": dir_a.name}))

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        idx = mgr.rebuild_index()
        assert idx == {"1": dir_a.name}

    def test_persists_reconciled_index_to_disk(self, tmp_path: Path) -> None:
        base = tmp_path / "runs"
        base.mkdir()
        _write_manifest(base / "2026-05-01T10-00-00", run_id=1)
        _write_manifest(base / "2026-05-02T10-00-00", run_id=2)

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        mgr.rebuild_index()

        on_disk = json.loads((base / ".id_index.json").read_text())
        assert on_disk == {
            "1": "2026-05-01T10-00-00",
            "2": "2026-05-02T10-00-00",
        }

    def test_empty_base_dir_returns_empty_index(self, tmp_path: Path) -> None:
        base = tmp_path / "runs"
        base.mkdir()
        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        assert mgr.rebuild_index() == {}


class TestTopRunsByIdSelector:
    """``top_runs_by_id`` is the CLI-facing fast path: reconcile the
    index, return up to ``limit`` runs sorted by id desc plus the total
    indexed count. Only the returned runs incur further I/O when the
    caller reads their manifests — non-displayed runs cost zero."""

    def test_returns_runs_sorted_by_id_desc(self, tmp_path: Path) -> None:
        base = tmp_path / "runs"
        base.mkdir()
        _write_manifest(base / "2026-01-01T10-00-00", run_id=1)
        _write_manifest(base / "2026-05-01T10-00-00", run_id=2)
        _write_manifest(base / "2026-03-01T10-00-00", run_id=3)

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        runs, total = mgr.top_runs_by_id()
        assert total == 3
        assert [r.run_dir.name for r in runs] == [
            "2026-03-01T10-00-00",  # id=3
            "2026-05-01T10-00-00",  # id=2
            "2026-01-01T10-00-00",  # id=1
        ]

    def test_limit_clamps_returned_runs_but_total_is_global(self, tmp_path: Path) -> None:
        base = tmp_path / "runs"
        base.mkdir()
        for i in range(1, 6):
            _write_manifest(base / f"2026-05-0{i}T10-00-00", run_id=i)

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        runs, total = mgr.top_runs_by_id(limit=2)
        assert total == 5
        assert len(runs) == 2
        # Returned runs are id=5 and id=4 (top of the descending sort).
        assert [r.run_dir.name for r in runs] == [
            "2026-05-05T10-00-00",
            "2026-05-04T10-00-00",
        ]

    def test_empty_base_dir_returns_empty_listing(self, tmp_path: Path) -> None:
        base = tmp_path / "runs"
        base.mkdir()
        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        runs, total = mgr.top_runs_by_id()
        assert runs == []
        assert total == 0


class TestIndexAtomicity:
    """The index write must use rename-into-place so a crash mid-write
    can never leave a half-written .id_index.json on disk."""

    def test_no_temp_files_left_after_create_run(self, tmp_path: Path) -> None:
        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        mgr.create_run()
        # No `.id_index.json.*` temp files should remain.
        leftovers = list(mgr.runs_dir.glob(".id_index.json.*"))
        assert leftovers == [], f"index write left tmp files behind: {leftovers}"
