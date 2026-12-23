"""Tests for RichBarRenderer using Rich's recorded-console mode so
output is deterministic and doesn't depend on a real TTY."""

from __future__ import annotations

import io

import pytest
from rich.console import Console

from fabricgym._cli.progress_renderer import RichBarRenderer
from fabricgym._domain.workloads.progress import ProgressEvent


def _make_console() -> Console:
    # force_terminal=True so Rich emits the bar; file=StringIO so we
    # can read what would have hit the terminal.
    return Console(
        file=io.StringIO(),
        force_terminal=True,
        width=120,
        legacy_windows=False,
    )


@pytest.mark.unit
class TestRichBarRenderer:
    def test_first_event_adds_task_for_each_level(self) -> None:
        console = _make_console()
        r = RichBarRenderer(console=console)
        r.start()
        r.render(
            ProgressEvent.of(("size", 1, 5, "1 MB"), ("iter", 1, 20)),
            eta={"size": None, "iter": None},
        )
        r.stop()
        # After rendering, the renderer's task map should have entries
        # for both labels.
        assert set(r._tasks.keys()) == {"size", "iter"}

    def test_label_disappearing_hides_task(self) -> None:
        console = _make_console()
        r = RichBarRenderer(console=console)
        r.start()
        r.render(
            ProgressEvent.of(("trial", 1, 1, "configuring")),
            eta={"trial": None},
        )
        # New event drops the "trial" label.
        r.render(
            ProgressEvent.of(("size", 1, 5), ("iter", 1, 20)),
            eta={"size": None, "iter": None},
        )
        # "trial" should be hidden (no longer in visible set).
        assert "trial" not in r._visible_labels
        assert "size" in r._visible_labels
        assert "iter" in r._visible_labels
        r.stop()

    def test_eta_value_reaches_progress_task(self) -> None:
        console = _make_console()
        r = RichBarRenderer(console=console)
        r.start()
        r.render(
            ProgressEvent.of(("iter", 5, 10)),
            eta={"iter": 25.0},
        )
        # The renderer stashes the latest broker-supplied ETA per label.
        assert r._latest_eta.get("iter") == 25.0
        r.stop()

    def test_total_one_level_renders_as_indeterminate(self) -> None:
        # Phase markers (total=1, current=1) shouldn't render as
        # 100%-solid bars; they're not a quantity being completed.
        # We pass total=None to Rich for those, which renders as a
        # pulse animation.
        console = _make_console()
        r = RichBarRenderer(console=console)
        r.start()
        r.render(
            ProgressEvent.of(("trial", 1, 1, "configuring")),
            eta={"trial": None},
        )
        task_id = r._tasks["trial"]
        assert r._progress is not None
        task = next(t for t in r._progress.tasks if t.id == task_id)
        assert task.total is None
        r.stop()

    def test_sibling_tasks_inherit_earliest_start_time(self) -> None:
        # When the trial task is created at run start and the size+iter
        # tasks appear a moment later (first "Running for data size"),
        # the elapsed-time column should show synced values across all
        # three rather than off-by-a-few-seconds-each.
        console = _make_console()
        r = RichBarRenderer(console=console)
        r.start()
        r.render(
            ProgressEvent.of(("trial", 1, 1, "configuring")),
            eta={"trial": None},
        )
        trial_start = r._task_start["trial"]
        # Some time later, the size+iter tasks are created.
        r.render(
            ProgressEvent.of(("size", 0, 5, "1 MB"), ("iteration", 0, 20)),
            eta={"size": None, "iteration": None},
        )
        # Trial task start unchanged; size/iter inherit it.
        assert r._task_start["trial"] == trial_start
        assert r._task_start["size"] == trial_start
        assert r._task_start["iteration"] == trial_start
        r.stop()

    def test_inner_reset_restarts_inner_and_outer_elapsed(self) -> None:
        # When iter resets to 0 at a size boundary, both iter's and
        # size's elapsed counters restart. Trial's stays put.
        console = _make_console()
        r = RichBarRenderer(console=console)
        r.start()
        r.render(
            ProgressEvent.of(("trial", 1, 1, "configuring")),
            eta={"trial": None},
        )
        original_trial_start = r._task_start["trial"]
        r.render(
            ProgressEvent.of(("size", 0, 5, "1 MB"), ("iteration", 5, 20)),
            eta={"size": None, "iteration": None},
        )
        # Now iter resets to 0 — size 2 starting.
        r.render(
            ProgressEvent.of(("size", 1, 5, "2 MB"), ("iteration", 0, 20)),
            eta={"size": None, "iteration": None},
        )
        # Trial unchanged; size and iter restarted.
        assert r._task_start["trial"] == original_trial_start
        assert r._task_start["size"] > original_trial_start
        assert r._task_start["iteration"] >= r._task_start["size"]
        r.stop()

    def test_stop_freezes_indeterminate_tasks_at_complete(self) -> None:
        # The trial bar pulses while indeterminate; once the run ends
        # via stop(), it should snap to a determinate "complete" state
        # so the final frame doesn't leave a pulsing bar frozen in
        # mid-cycle.
        console = _make_console()
        r = RichBarRenderer(console=console)
        r.start()
        r.render(
            ProgressEvent.of(("trial", 1, 1, "finalizing trial")),
            eta={"trial": None},
        )
        task_id = r._tasks["trial"]
        assert r._progress is not None
        task_before = next(t for t in r._progress.tasks if t.id == task_id)
        assert task_before.total is None  # was indeterminate
        r.stop()
        task_after = next(t for t in r._progress.tasks if t.id == task_id)
        assert task_after.total == 1
        assert task_after.completed == 1

    def test_quantifiable_level_keeps_its_total(self) -> None:
        # Sanity: total > 1 levels still get their real total.
        console = _make_console()
        r = RichBarRenderer(console=console)
        r.start()
        r.render(
            ProgressEvent.of(("iter", 3, 20)),
            eta={"iter": 85.0},
        )
        task_id = r._tasks["iter"]
        assert r._progress is not None
        task = next(t for t in r._progress.tasks if t.id == task_id)
        assert task.total == 20
        assert task.completed == 3
        r.stop()
