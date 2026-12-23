"""Tests for ResultManager orphan-marker sweep."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from fabricgym._results import ResultManager


def _dead_pid() -> int:
    """Spawn a trivial subprocess, wait for it to exit, and return its PID.

    The returned PID is guaranteed dead at the moment of return. PIDs are
    not reused immediately on Linux/macOS, so it stays dead for the
    duration of the test.
    """
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


def _write_marker(runs: Path, run_id: str, pid: int) -> Path:
    """Write a `.in_progress.<run_id>` marker file containing the given PID."""
    marker = runs / f".in_progress.{run_id}"
    marker.write_text(f"{pid}\n")
    return marker


def test_debug_dir_is_sibling_of_runs(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    mgr = ResultManager(results_root=tmp_path)
    assert mgr._debug_dir == tmp_path / "debug"


def test_sweep_removes_marker_for_committed_run(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    run_dir = runs / "2026-05-18T11-00-00"
    run_dir.mkdir()
    (run_dir / "manifest.json").write_text(json.dumps({"id": 1}))
    marker = _write_marker(runs, "2026-05-18T11-00-00", _dead_pid())

    mgr = ResultManager(results_root=tmp_path)
    mgr._sweep_orphan_markers()

    assert run_dir.is_dir()
    assert not marker.exists()


def test_sweep_rmdirs_empty_orphan_and_removes_marker(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    run_dir = runs / "2026-05-18T11-05-00"
    run_dir.mkdir()
    marker = _write_marker(runs, "2026-05-18T11-05-00", _dead_pid())

    mgr = ResultManager(results_root=tmp_path)
    mgr._sweep_orphan_markers()

    assert not run_dir.exists()
    assert not marker.exists()


def test_sweep_moves_content_orphan_to_debug(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    run_dir = runs / "2026-05-18T11-10-00"
    run_dir.mkdir()
    (run_dir / "partial.log").write_text("trace")
    marker = _write_marker(runs, "2026-05-18T11-10-00", _dead_pid())

    mgr = ResultManager(results_root=tmp_path)
    mgr._sweep_orphan_markers()

    assert not run_dir.exists()
    debug = tmp_path / "debug" / "2026-05-18T11-10-00"
    assert debug.is_dir()
    assert (debug / "partial.log").read_text() == "trace"
    assert not marker.exists()


def test_sweep_removes_marker_when_dir_already_gone(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    marker = _write_marker(runs, "2026-05-18T11-15-00", _dead_pid())

    mgr = ResultManager(results_root=tmp_path)
    mgr._sweep_orphan_markers()

    assert not marker.exists()


def test_sweep_handles_no_markers(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    mgr = ResultManager(results_root=tmp_path)
    mgr._sweep_orphan_markers()  # should not raise


def test_sweep_does_not_touch_unmarked_orphans(tmp_path: Path) -> None:
    """An old empty dir without a marker is left alone (could be from
    pre-marker tooling)."""
    runs = tmp_path / "runs"
    runs.mkdir()
    pre_existing = runs / "2026-04-01T12-00-00"
    pre_existing.mkdir()

    mgr = ResultManager(results_root=tmp_path)
    mgr._sweep_orphan_markers()

    assert pre_existing.is_dir()


def test_create_run_sweeps_orphans_first(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    orphan = runs / "2026-05-18T11-20-00"
    orphan.mkdir()
    (orphan / "partial.log").write_text("trace")
    marker = _write_marker(runs, "2026-05-18T11-20-00", _dead_pid())

    mgr = ResultManager(results_root=tmp_path)
    new = mgr.create_run()  # triggers sweep

    assert not orphan.exists()
    debug = tmp_path / "debug" / "2026-05-18T11-20-00"
    assert debug.is_dir()
    assert (debug / "partial.log").exists()
    assert not marker.exists()
    # Newly created run still works.
    assert new.run_dir.exists()


def test_run_scope_factory_returns_usable_context_manager(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    mgr = ResultManager(results_root=tmp_path)

    with mgr.run_scope(run_id="2026-05-18T11-25-00") as scope:
        assert scope.run_dir == runs / "2026-05-18T11-25-00"
        assert scope.run_dir.is_dir()
        assert scope.marker_path == runs / ".in_progress.2026-05-18T11-25-00"
        assert scope.marker_path.is_file()
        # Marker carries our PID.
        assert scope.marker_path.read_text().strip() == str(os.getpid())
        # Simulate a committed run.
        (scope.run_dir / "manifest.json").write_text('{"id": 1}')

    assert scope.run_dir.is_dir()
    assert not scope.marker_path.exists()


def test_sweep_skips_live_owner_marker(tmp_path: Path) -> None:
    """Regression: sweep must not finalize a marker whose owning process is alive.

    This guards the in-band case (create_run called from inside the current
    scope, so the marker's PID is the calling process) AND the cross-process
    case (a concurrent `fabricgym run` in another shell whose PID is also
    alive). Without the liveness check, the sweep would misclassify either
    as a crashed orphan and silently relocate artifacts to debug/.
    """
    runs = tmp_path / "runs"
    runs.mkdir()

    run_id = "2026-05-18T11-30-00"
    run_dir = runs / run_id
    run_dir.mkdir()
    (run_dir / "artifacts").mkdir()
    (run_dir / "artifacts" / "kept.txt").write_text("plugin output")
    # Marker owned by THIS test process — guaranteed alive.
    marker = _write_marker(runs, run_id, os.getpid())

    mgr = ResultManager(results_root=tmp_path)
    mgr._sweep_orphan_markers()

    assert run_dir.is_dir()
    assert (run_dir / "artifacts" / "kept.txt").read_text() == "plugin output"
    assert marker.is_file()
    assert not (tmp_path / "debug" / run_id).exists()


def test_sweep_finalizes_dead_orphans_alongside_live_runs(tmp_path: Path) -> None:
    """Two markers — one dead, one alive. Sweep finalizes only the dead one."""
    runs = tmp_path / "runs"
    runs.mkdir()

    # Dead orphan from a prior crash.
    orphan_id = "2026-05-18T10-00-00"
    orphan = runs / orphan_id
    orphan.mkdir()
    (orphan / "partial.log").write_text("from prior crash")
    orphan_marker = _write_marker(runs, orphan_id, _dead_pid())

    # Live concurrent run.
    live_id = "2026-05-18T11-30-00"
    live = runs / live_id
    live.mkdir()
    (live / "artifacts").mkdir()
    live_marker = _write_marker(runs, live_id, os.getpid())

    mgr = ResultManager(results_root=tmp_path)
    mgr._sweep_orphan_markers()

    # Dead orphan finalized.
    assert not orphan.exists()
    assert (tmp_path / "debug" / orphan_id / "partial.log").exists()
    assert not orphan_marker.exists()
    # Live run untouched.
    assert live.is_dir()
    assert (live / "artifacts").is_dir()
    assert live_marker.is_file()


def test_sweep_treats_unreadable_marker_as_alive(tmp_path: Path) -> None:
    """Conservative on errors: empty/malformed markers are treated as alive
    and skipped, so a corrupt marker lingers rather than risking a clobber."""
    runs = tmp_path / "runs"
    runs.mkdir()

    run_id = "2026-05-18T12-00-00"
    run_dir = runs / run_id
    run_dir.mkdir()
    (run_dir / "partial.log").write_text("would be moved if treated as dead")
    # Empty marker — no PID written.
    marker = runs / f".in_progress.{run_id}"
    marker.touch()

    mgr = ResultManager(results_root=tmp_path)
    mgr._sweep_orphan_markers()

    assert run_dir.is_dir()
    assert marker.is_file()
    assert not (tmp_path / "debug" / run_id).exists()


def test_sweep_treats_malformed_marker_as_alive(tmp_path: Path) -> None:
    """Non-integer marker contents are treated as alive (conservative)."""
    runs = tmp_path / "runs"
    runs.mkdir()

    run_id = "2026-05-18T12-05-00"
    run_dir = runs / run_id
    run_dir.mkdir()
    marker = runs / f".in_progress.{run_id}"
    marker.write_text("not-a-pid\n")

    mgr = ResultManager(results_root=tmp_path)
    mgr._sweep_orphan_markers()

    assert run_dir.is_dir()
    assert marker.is_file()
