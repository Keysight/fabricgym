"""Tests for RunScope context manager lifecycle."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fabricgym._results.run_scope import RunScope


def _make_scope(results_root: Path, run_id: str = "2026-05-18T10-00-00") -> RunScope:
    return RunScope(
        run_dir=results_root / "runs" / run_id,
        marker_path=results_root / "runs" / f".in_progress.{run_id}",
        debug_root=results_root / "debug",
    )


def test_enter_creates_run_dir_and_marker(tmp_path: Path) -> None:
    scope = _make_scope(tmp_path)
    with scope:
        assert scope.run_dir.is_dir()
        assert scope.marker_path.is_file()


def test_exit_with_manifest_keeps_dir_and_removes_marker(tmp_path: Path) -> None:
    scope = _make_scope(tmp_path)
    with scope:
        (scope.run_dir / "manifest.json").write_text(json.dumps({"id": 1}))
    assert scope.run_dir.is_dir()
    assert (scope.run_dir / "manifest.json").is_file()
    assert not scope.marker_path.exists()


def test_exit_with_empty_dir_removes_dir_and_marker(tmp_path: Path) -> None:
    scope = _make_scope(tmp_path)
    with scope:
        pass  # nothing written
    assert not scope.run_dir.exists()
    assert not scope.marker_path.exists()


def test_exit_with_content_but_no_manifest_moves_to_debug(tmp_path: Path) -> None:
    scope = _make_scope(tmp_path)
    with scope:
        (scope.run_dir / "partial.log").write_text("crash trace")
    assert not scope.run_dir.exists()
    debug_dir = tmp_path / "debug" / "2026-05-18T10-00-00"
    assert debug_dir.is_dir()
    assert (debug_dir / "partial.log").read_text() == "crash trace"
    assert not scope.marker_path.exists()


def test_exit_with_invalid_manifest_treated_as_uncommitted(tmp_path: Path) -> None:
    scope = _make_scope(tmp_path)
    with scope:
        (scope.run_dir / "manifest.json").write_text("not valid json {{{")
        (scope.run_dir / "side.txt").write_text("kept for debug")
    # Invalid manifest = uncommitted, so it goes to debug.
    assert not scope.run_dir.exists()
    debug_dir = tmp_path / "debug" / "2026-05-18T10-00-00"
    assert debug_dir.is_dir()
    assert (debug_dir / "manifest.json").exists()
    assert (debug_dir / "side.txt").exists()


def test_exit_propagates_exception(tmp_path: Path) -> None:
    scope = _make_scope(tmp_path)
    with pytest.raises(RuntimeError, match="boom"):
        with scope:
            raise RuntimeError("boom")
    # Cleanup still ran.
    assert not scope.run_dir.exists()
    assert not scope.marker_path.exists()


def test_debug_move_announced_on_stderr(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The rescue message must include BOTH source and destination paths so
    callers can reconcile any prior log lines that referenced files under
    the original run_dir — those references survive the move (the files
    are inside the dir that moved), but the path prefix changes from
    ``<results>/runs/<id>`` to ``<results>/debug/<id>``."""
    scope = _make_scope(tmp_path)
    src = scope.run_dir
    with scope:
        (scope.run_dir / "partial.log").write_text("x")
    err = capsys.readouterr().err
    assert "Crash artifacts moved" in err
    assert "manifest never written" in err
    # Both paths must be present so a log-grep can build a redirect.
    assert str(src) in err
    assert "/debug/" in err
