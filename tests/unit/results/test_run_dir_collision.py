"""Run directories are named to second resolution, so two runs that finish
inside the same second must not land on the same directory.

Observed on a physical testbed: a trials session reported "2 passed" but the
second run's save overwrote the first's manifest.json, and .id_index.json
ended up with two distinct run IDs pointing at one path. No error anywhere.

The dir name is a format contract (`%Y-%m-%dT%H-%M-%S` is strptime'd by
storage and viewers, and lexicographic order is relied on for
"latest"), so the fix advances to the next free second rather than changing
the format.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from fabricgym._results import ResultManager


@pytest.fixture
def manager(tmp_path: Path) -> ResultManager:
    return ResultManager(results_root=tmp_path, repo_root=tmp_path)


def _commit(run_dir: Path, marker: str) -> None:
    """Write a valid manifest, making the dir a committed run."""
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "manifest.json").write_text(json.dumps({"run_id": marker}))


class TestCommittedRunIsNeverOverwritten:
    def test_second_run_in_same_second_gets_its_own_dir(self, manager: ResultManager) -> None:
        ts = datetime(2026, 8, 14, 19, 39, 28).astimezone()

        first = manager.create_run(timestamp=ts, id=13)
        _commit(first.path, "first")

        second = manager.create_run(timestamp=ts, id=14)

        assert second.path != first.path

    def test_first_runs_manifest_survives(self, manager: ResultManager) -> None:
        ts = datetime(2026, 8, 14, 19, 39, 28).astimezone()

        first = manager.create_run(timestamp=ts, id=13)
        _commit(first.path, "first")

        manager.create_run(timestamp=ts, id=14)

        assert json.loads((first.path / "manifest.json").read_text())["run_id"] == "first"

    def test_distinct_ids_map_to_distinct_dirs_in_index(self, manager: ResultManager) -> None:
        ts = datetime(2026, 8, 14, 19, 39, 28).astimezone()

        first = manager.create_run(timestamp=ts, id=13)
        _commit(first.path, "first")
        second = manager.create_run(timestamp=ts, id=14)
        _commit(second.path, "second")

        index = json.loads((manager.runs_dir / ".id_index.json").read_text())

        assert index["13"] != index["14"]

    def test_dir_name_stays_strptime_parseable(self, manager: ResultManager) -> None:
        """Storage and viewers strptime the dir name."""
        ts = datetime(2026, 8, 14, 19, 39, 28).astimezone()

        first = manager.create_run(timestamp=ts, id=13)
        _commit(first.path, "first")
        second = manager.create_run(timestamp=ts, id=14)

        parsed = datetime.strptime(second.path.name, "%Y-%m-%dT%H-%M-%S")

        assert parsed == datetime(2026, 8, 14, 19, 39, 29)

    def test_third_collision_keeps_advancing(self, manager: ResultManager) -> None:
        ts = datetime(2026, 8, 14, 19, 39, 28).astimezone()

        paths = []
        for run_id in (13, 14, 15):
            run = manager.create_run(timestamp=ts, id=run_id)
            _commit(run.path, str(run_id))
            paths.append(run.path)

        assert len({p.name for p in paths}) == 3

    def test_later_run_sorts_after_earlier_run(self, manager: ResultManager) -> None:
        """manager.get_latest_run relies on lexicographic == chronological."""
        ts = datetime(2026, 8, 14, 19, 39, 28).astimezone()

        first = manager.create_run(timestamp=ts, id=13)
        _commit(first.path, "first")
        second = manager.create_run(timestamp=ts, id=14)

        assert second.path.name > first.path.name


class TestRunScopePathStillReusesItsDirectory:
    """`fabricgym run` wraps the save in a RunScope that has *already*
    mkdir'd `<base>/<run_id>/`. Per ResultManager.run_scope's contract, "the
    storage layer's own create_run call inside save() re-uses this scope's
    run_dir". So create_run must reuse *our own* scope's directory rather
    than skipping past it — otherwise the scope's marker and its
    debug-preservation logic point at an abandoned path.

    Ownership is established by the scope's `.in_progress.<run_id>` marker
    holding our PID, which no other process can forge. Driven through the
    real RunScope here: an approximation (bare mkdir, no marker) would pass
    against a check that is too permissive and hide a clobber.
    """

    def test_create_run_inside_real_scope_reuses_the_scope_dir(
        self, manager: ResultManager
    ) -> None:
        run_id = "2026-08-14T19-39-28"
        ts = datetime(2026, 8, 14, 19, 39, 28).astimezone()

        with manager.run_scope(run_id=run_id) as scope:
            run = manager.create_run(timestamp=ts, id=13)
            reused = run.path == scope.run_dir
            _commit(run.path, run_id)  # commit so __exit__ keeps the dir

        assert reused

    def test_scope_dir_with_partial_artifacts_is_still_reused(self, manager: ResultManager) -> None:
        """Content but no manifest yet = our in-progress run, not a collision."""
        run_id = "2026-08-14T19-39-28"
        ts = datetime(2026, 8, 14, 19, 39, 28).astimezone()

        with manager.run_scope(run_id=run_id) as scope:
            (scope.run_dir / "topology.json").write_text("{}")
            run = manager.create_run(timestamp=ts, id=13)
            reused = run.path == scope.run_dir
            _commit(run.path, run_id)

        assert reused


class TestForeignDirectoriesAreNeverClaimed:
    """The dangerous case: another *live* process holds that second. A
    check-then-act test for a committed manifest would see no manifest yet
    and clobber it; ownership must be decided by the marker's PID.
    """

    def test_live_foreign_scope_dir_is_not_stolen(self, manager: ResultManager) -> None:
        ts = datetime(2026, 8, 14, 19, 39, 28).astimezone()
        foreign_dir = manager.runs_dir / "2026-08-14T19-39-28"
        foreign_dir.mkdir(parents=True)
        # PID 1 always exists, so the sweep treats this owner as alive.
        (manager.runs_dir / ".in_progress.2026-08-14T19-39-28").write_text("1\n")

        run = manager.create_run(timestamp=ts, id=13)

        assert run.path != foreign_dir

    def test_unowned_dir_without_manifest_is_not_claimed(self, manager: ResultManager) -> None:
        """No marker and no manifest is ambiguous. Advance rather than risk
        writing into a directory some other writer is using."""
        ts = datetime(2026, 8, 14, 19, 39, 28).astimezone()
        stray = manager.runs_dir / "2026-08-14T19-39-28"
        stray.mkdir(parents=True)

        run = manager.create_run(timestamp=ts, id=13)

        assert run.path != stray


class TestUnaffectedBehavior:
    def test_non_colliding_timestamp_is_used_verbatim(self, manager: ResultManager) -> None:
        ts = datetime(2026, 8, 14, 19, 39, 28).astimezone()
        first = manager.create_run(timestamp=ts, id=13)
        _commit(first.path, "first")

        later = manager.create_run(timestamp=ts + timedelta(seconds=5), id=14)

        assert later.path.name == "2026-08-14T19-39-33"
