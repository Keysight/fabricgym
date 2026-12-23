"""Progress renderer strategies.

The broker forwards each ProgressEvent + a per-level ETA dict to the
active renderer. Three concrete strategies (selected once per run):

- ``NullRenderer``: no output. Used for --progress=off or -q/--quiet.
- ``LogLineRenderer``: one structlog INFO line per event. Used for
  non-TTY stderr (CI, pipes, `tee` to a file).
- ``RichBarRenderer``: animated Rich progress bar (TTY stderr).

The protocol is intentionally minimal: ``start`` / ``render`` / ``stop``.
"""

from __future__ import annotations

import sys
from time import monotonic
from typing import Protocol

import structlog
from rich.console import Console
from rich.progress import (
    BarColumn,
    Progress,
    TaskID,
    TaskProgressColumn,
    TextColumn,
)
from rich.text import Text

from fabricgym._domain.workloads.progress import ProgressEvent, ProgressLevel

_log = structlog.get_logger(__name__)


class ProgressRenderer(Protocol):
    def start(self) -> None: ...
    def render(self, event: ProgressEvent, eta: dict[str, float | None]) -> None: ...
    def stop(self) -> None: ...


class NullRenderer:
    """Drops every event. Used when progress is disabled."""

    def start(self) -> None: ...

    def render(self, event: ProgressEvent, eta: dict[str, float | None]) -> None: ...

    def stop(self) -> None: ...


class LogLineRenderer:
    """One structlog INFO line per event.

    The line is rendered through fabricgym's existing structlog pipeline
    so it inherits whatever sink (stdout, JSON) ``configure_logging``
    set up. Fields are flattened so ``grep size=3/5`` works."""

    def start(self) -> None: ...

    def render(self, event: ProgressEvent, eta: dict[str, float | None]) -> None:
        fields: dict[str, str | float] = {}
        for lv in event.levels:
            value = f"{lv.current}/{lv.total}"
            if lv.detail is not None:
                value = f"{value}({lv.detail})"
            fields[lv.label] = value
            eta_val = eta.get(lv.label)
            if eta_val is not None:
                fields[f"eta_{lv.label}"] = round(eta_val)
        _log.info("workload_progress", **fields)

    def stop(self) -> None: ...


def _fmt_seconds(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 60:
        return f"{int(seconds)}s"
    minutes, secs = divmod(int(seconds), 60)
    if minutes < 60:
        return f"{minutes}m{secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m"


class _BrokerEtaColumn(TextColumn):
    """Progress column that pulls per-label ETA from the renderer's
    broker-supplied dict instead of Rich's built-in time-remaining
    estimate (which doesn't know about phase transitions)."""

    def __init__(self, renderer: "RichBarRenderer") -> None:
        super().__init__("")
        self._renderer = renderer

    def render(self, task) -> Text:  # type: ignore[override]
        label = task.fields.get("label")
        if label is None:
            return Text("")
        eta = self._renderer._latest_eta.get(label)
        if eta is None:
            return Text("ETA —", style="dim")
        return Text(f"ETA {_fmt_seconds(eta)}", style="dim")


class _IndeterminateAwareProgressColumn(TaskProgressColumn):
    """Like TaskProgressColumn but blank when the task is indeterminate
    (Rich's TaskProgressColumn shows "?" for total=None tasks, which
    reads as "broken" rather than "phase marker, no quantity here")."""

    def render(self, task) -> Text:  # type: ignore[override]
        if task.total is None:
            return Text("", style="dim")
        return super().render(task)


def _fmt_elapsed_hms(seconds: float) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}"


class _PerTaskElapsedColumn(TextColumn):
    """Per-task elapsed counter with two coordination rules:

    1. **Sibling sync at creation**: when a new task is added while
       sibling tasks already exist, it inherits the earliest sibling's
       start time. Without this, the trial task (created at the first
       phase event) and the size+iter tasks (created a few seconds
       later at the first "Running for data size") show off-by-a-few-
       seconds elapsed values that read as a bug.

    2. **Reset on level transitions**: when a level's current value
       resets (e.g., iter goes from total_iters back to 0 at a size
       boundary), the renderer restarts that task's elapsed AND the
       immediately-outer task's elapsed — a new size's work has begun,
       so showing accumulated time from the prior size would mislead.
       The outermost task (trial) is never affected by inner resets,
       so its counter continues to reflect total run lifetime."""

    def __init__(self, renderer: "RichBarRenderer") -> None:
        super().__init__("")
        self._renderer = renderer

    def render(self, task) -> Text:  # type: ignore[override]
        label = task.fields.get("label")
        if label is None or label not in self._renderer._task_start:
            return Text("")
        elapsed = monotonic() - self._renderer._task_start[label]
        return Text(_fmt_elapsed_hms(elapsed), style="dim")


class RichBarRenderer:
    """Animated Rich progress bar, one task per level label.

    Tasks are added on first sight of a label; labels that disappear
    from the latest event are hidden (e.g. the "trial → size+iter"
    transition a size-sweeping workload makes). The ETA column reads from
    ``self._latest_eta`` (broker-supplied) so phase-transition cost
    is reflected — Rich's built-in time-remaining estimate can't
    know about that."""

    def __init__(self, console: Console | None = None) -> None:
        self._console = console or Console(file=sys.stderr)
        self._latest_eta: dict[str, float | None] = {}
        self._tasks: dict[str, TaskID] = {}
        self._visible_labels: set[str] = set()
        self._progress: Progress | None = None
        self._task_start: dict[str, float] = {}
        self._last_level: dict[str, ProgressLevel] = {}

    def start(self) -> None:
        self._progress = Progress(
            TextColumn("[bold]{task.fields[label]}[/bold]"),
            BarColumn(),
            _IndeterminateAwareProgressColumn(),
            TextColumn("{task.fields[detail]}"),
            _PerTaskElapsedColumn(self),
            _BrokerEtaColumn(self),
            console=self._console,
            transient=False,
        )
        self._progress.start()

    def render(self, event: ProgressEvent, eta: dict[str, float | None]) -> None:
        assert self._progress is not None, "render() called before start()"
        self._latest_eta.update(eta)

        event_labels = {lv.label for lv in event.levels}

        for label in list(self._tasks.keys()):
            if label not in event_labels and label in self._visible_labels:
                self._progress.update(self._tasks[label], visible=False)
                self._visible_labels.discard(label)

        for depth, lv in enumerate(event.levels):
            prev = self._last_level.get(lv.label)
            # total=1 levels are phase markers (configuring, finalizing,
            # etc.) — not quantifiable progress. Pass total=None so Rich
            # renders an indeterminate pulse instead of a 100% bar.
            rich_total: float | None = None if lv.total == 1 else lv.total
            if lv.label not in self._tasks:
                self._tasks[lv.label] = self._progress.add_task(
                    description="",
                    total=rich_total,
                    label=lv.label,
                    detail=lv.detail or "",
                )
                # Sibling sync: inherit the earliest sibling task's
                # start so trial+size+iter created within seconds of
                # each other show synchronized elapsed.
                if self._task_start:
                    self._task_start[lv.label] = min(self._task_start.values())
                else:
                    self._task_start[lv.label] = monotonic()
            elif prev is not None and lv.current < prev.current:
                # Inner level reset (e.g., iter went from total back to
                # 0 at a size boundary) — restart this task's elapsed
                # and the immediately-outer task's elapsed too. The
                # outermost task (trial) is never reset by inner level
                # transitions; its counter tracks total run lifetime.
                now = monotonic()
                self._task_start[lv.label] = now
                if depth > 0:
                    outer_label = event.levels[depth - 1].label
                    if outer_label in self._task_start:
                        self._task_start[outer_label] = now
            self._progress.update(
                self._tasks[lv.label],
                completed=lv.current,
                total=rich_total,
                detail=lv.detail or "",
                visible=True,
            )
            self._visible_labels.add(lv.label)
            self._last_level[lv.label] = lv

    def stop(self) -> None:
        if self._progress is not None:
            # Before stopping, freeze any indeterminate (pulsing) tasks
            # in a determinate "complete" state so the final rendered
            # frame doesn't leave a phase marker pulsing on a stopped
            # renderer.
            for label, task_id in self._tasks.items():
                if label not in self._visible_labels:
                    continue
                task = next((t for t in self._progress.tasks if t.id == task_id), None)
                if task is not None and task.total is None:
                    self._progress.update(task_id, total=1, completed=1)
            self._progress.stop()


def select_renderer(
    *,
    mode: str,
    quiet: bool,
    isatty: bool,
) -> ProgressRenderer:
    """Pick a renderer based on CLI flags and stderr TTY state.

    Precedence: quiet > explicit mode > auto-pick.
    Unknown ``mode`` values fall back to auto-pick (don't crash a run
    over a stale config value)."""

    if quiet or mode == "off":
        return NullRenderer()
    if mode == "bar":
        return RichBarRenderer()
    if mode == "log":
        return LogLineRenderer()
    # auto or unknown
    return RichBarRenderer() if isatty else LogLineRenderer()
