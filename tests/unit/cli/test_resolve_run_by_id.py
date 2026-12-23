"""Tests for fabricgym._cli.resolve_run_by_id.

Covers:
- A: duplicate-ID detection — when two runs share an ``id`` in their
  manifests, resolve must warn (listing every match with its timestamp)
  and return the newest, instead of silently returning whichever
  ``list_runs`` happened to encounter first.
- B: index-file fast path — the advisory ``.id_index.json`` should be
  consulted before the full scan, with the manifest still authoritative
  on disagreement.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterator

import pytest
import typer


@pytest.fixture
def results_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point ResultManager at an isolated results root via env var; yields its runs dir."""
    root = tmp_path / "runs"
    root.mkdir()
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path))
    yield root


def _write_run(root: Path, timestamp_dir: str, run_id: int) -> Path:
    """Create a results/runs/<timestamp>/manifest.json with metadata.id."""
    run_dir = root / timestamp_dir
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "id": run_id,
        "run_id": timestamp_dir,
        "timestamp": timestamp_dir,
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest))
    return run_dir


class TestDuplicateIdWarning:
    def test_returns_newest_when_two_runs_share_id_and_warns(
        self, results_root: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from fabricgym._cli import resolve_run_by_id

        older = "2026-01-01T10-00-00"
        newer = "2026-05-01T10-00-00"
        _write_run(results_root, older, run_id=42)
        _write_run(results_root, newer, run_id=42)

        run = resolve_run_by_id(42)

        # Returns the newer run (preserves existing newest-first behavior).
        assert run.run_dir.name == newer

        captured = capsys.readouterr()
        combined = captured.out + captured.err
        # Warning must surface and name every matching run_dir, so the
        # user has enough information to disambiguate or rename.
        assert "42" in combined
        assert older in combined
        assert newer in combined
        assert "warning" in combined.lower() or "duplicate" in combined.lower()

    def test_single_match_returns_it_without_warning(
        self, results_root: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from fabricgym._cli import resolve_run_by_id

        _write_run(results_root, "2026-05-01T10-00-00", run_id=7)

        run = resolve_run_by_id(7)

        assert run.run_dir.name == "2026-05-01T10-00-00"
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert "warning" not in combined.lower()
        assert "duplicate" not in combined.lower()

    def test_no_match_exits_nonzero(self, results_root: Path) -> None:
        from fabricgym._cli import resolve_run_by_id

        _write_run(results_root, "2026-05-01T10-00-00", run_id=1)

        with pytest.raises(typer.Exit) as excinfo:
            resolve_run_by_id(999)
        assert excinfo.value.exit_code == 1


class TestIndexFastPath:
    """resolve_run_by_id must consult the .id_index.json fast path so it
    doesn't have to load every manifest on every lookup."""

    def test_uses_index_and_does_not_scan_other_manifests(
        self, results_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Write the target run, pre-write a matching index entry, then
        sabotage list_runs to raise if it's called. A successful lookup
        proves the index path was used and never fell through to the
        scan."""
        from fabricgym._cli import resolve_run_by_id

        target = _write_run(results_root, "2026-05-01T10-00-00", run_id=314)
        (results_root / ".id_index.json").write_text(json.dumps({"314": target.name}))

        from fabricgym._results import manager as mgr_mod

        def _fail(_self):  # noqa: ANN001
            raise AssertionError("list_runs() must not be called when index is fresh")

        monkeypatch.setattr(mgr_mod.ResultManager, "list_runs", _fail)

        run = resolve_run_by_id(314)
        assert run.run_dir.name == target.name


class TestResultsListUsesIndex:
    """`fabricgym results list` must drive off the index rather than
    walking every manifest. The whole win is "don't re-read every
    directory every time" — guard it explicitly."""

    def test_results_list_does_not_call_list_runs(
        self, results_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Write three runs, sabotage list_runs() to raise. If `results
        list` still produces output, the index-driven path is in use.

        The cost model: only the displayed rows incur manifest reads
        (load_metadata in top_runs_by_id, plus load_manifest/get_tags
        in the renderer). The other runs cost only a directory listing
        diff, which is what `rebuild_index` does cheaply."""
        from typer.testing import CliRunner

        from fabricgym._cli.results import results_app

        _write_run(results_root, "2026-01-01T10-00-00", run_id=1)
        _write_run(results_root, "2026-03-01T10-00-00", run_id=2)
        _write_run(results_root, "2026-05-01T10-00-00", run_id=3)

        from fabricgym._results import manager as mgr_mod

        def _fail(_self):  # noqa: ANN001
            raise AssertionError(
                "list_runs() must not be called by `results list` when the index path is wired up"
            )

        monkeypatch.setattr(mgr_mod.ResultManager, "list_runs", _fail)

        result = CliRunner().invoke(results_app, ["list"])
        assert result.exit_code == 0
        # Highest id renders, proving the index-driven selection ran.
        assert "2026-05-01T10-00-00" in result.output
