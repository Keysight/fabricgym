"""Progress event broker.

Owns the run-lifetime state for one progress subsystem:
- Forwards plugin-emitted ProgressEvents to the active renderer.
- Tracks per-level timing observationally and computes ETA.
- Catches plugin-side / renderer-side failures so a buggy progress
  emission can never abort a real workload.
"""

from __future__ import annotations

from collections import defaultdict, deque
from statistics import median
from time import monotonic
from typing import Protocol

import structlog

from fabricgym._domain.workloads.progress import ProgressEvent, ProgressLevel

_log = structlog.get_logger(__name__)

_STEP_WINDOW = 8
_TRANSITION_WINDOW = 4


class _Renderer(Protocol):
    def start(self) -> None: ...
    def render(self, event: ProgressEvent, eta: dict[str, float | None]) -> None: ...
    def stop(self) -> None: ...


class _NullRenderer:
    """Internal-only null renderer used when the real one fails. The
    public NullRenderer lives in cli/progress_renderer.py."""

    def start(self) -> None: ...
    def render(self, event: ProgressEvent, eta: dict[str, float | None]) -> None: ...
    def stop(self) -> None: ...


def _revalidate(event: ProgressEvent) -> None:
    """Re-run validation; raises ValueError on bad event.

    ProgressEvent normally validates at construction, but plugins can
    forge bad shapes via object.__setattr__ on the frozen dataclass.
    The broker is the last line of defense before the renderer."""

    if not event.levels:
        raise ValueError("ProgressEvent.levels must be non-empty")
    for lv in event.levels:
        if lv.total < 1 or not (0 <= lv.current <= lv.total):
            raise ValueError(
                f"ProgressLevel(label={lv.label!r}) out of bounds: "
                f"current={lv.current}, total={lv.total}"
            )


class ProgressBroker:
    def __init__(self, renderer: _Renderer) -> None:
        self._renderer = renderer
        self._step_history: dict[str, deque[float]] = defaultdict(
            lambda: deque(maxlen=_STEP_WINDOW)
        )
        self._transition_history: dict[str, deque[float]] = defaultdict(
            lambda: deque(maxlen=_TRANSITION_WINDOW)
        )
        self._last_event_at: dict[str, float] = {}
        self._last_level: dict[str, ProgressLevel] = {}
        self._invalid_counts: dict[str, int] = defaultdict(int)
        self._first_invalid_logged: set[str] = set()

    def mark_run_start(self) -> None:
        try:
            self._renderer.start()
        except Exception as exc:
            _log.warning("progress_renderer_failed", phase="start", error=str(exc))
            self._renderer = _NullRenderer()

    def emit(self, event: ProgressEvent) -> None:
        try:
            _revalidate(event)
        except ValueError as exc:
            self._record_invalid(str(exc))
            return

        now = monotonic()
        self._update_timings(event, now)
        eta = self._compute_eta(event)
        try:
            self._renderer.render(event, eta)
        except Exception as exc:
            _log.warning("progress_renderer_failed", phase="render", error=str(exc))
            self._renderer = _NullRenderer()

    def mark_run_end(self) -> None:
        if self._invalid_counts:
            _log.warning(
                "progress_event_invalid_summary",
                counts=dict(self._invalid_counts),
            )
        try:
            self._renderer.stop()
        except Exception as exc:
            _log.warning("progress_renderer_failed", phase="stop", error=str(exc))

    # --- internals ---------------------------------------------------

    def _record_invalid(self, reason: str) -> None:
        self._invalid_counts[reason] += 1
        if reason not in self._first_invalid_logged:
            self._first_invalid_logged.add(reason)
            _log.warning("progress_event_invalid", reason=reason)

    def _update_timings(self, event: ProgressEvent, now: float) -> None:
        for depth, lv in enumerate(event.levels):
            prev = self._last_level.get(lv.label)
            prev_at = self._last_event_at.get(lv.label)

            if prev is None:
                pass
            elif lv.current == prev.current + 1 and prev_at is not None:
                self._step_history[lv.label].append(now - prev_at)
            elif lv.current < prev.current and depth > 0 and prev_at is not None:
                # Inner level reset (e.g. iter 20 → 0 between sizes).
                # Record the gap against the outer level immediately to
                # the left as a phase-transition cost.
                outer_label = event.levels[depth - 1].label
                self._transition_history[outer_label].append(now - prev_at)

            self._last_event_at[lv.label] = now
            self._last_level[lv.label] = lv

    def _compute_eta(self, event: ProgressEvent) -> dict[str, float | None]:
        eta: dict[str, float | None] = {}
        for lv in event.levels:
            if lv.total == 1:
                # Indeterminate / phase-marker level — no meaningful ETA.
                eta[lv.label] = None
                continue
            samples = self._step_history.get(lv.label)
            if not samples:
                eta[lv.label] = None
                continue
            step = median(samples)
            remaining = max(0, lv.total - lv.current)
            eta[lv.label] = remaining * step

        for depth in range(len(event.levels) - 1):
            lv = event.levels[depth]
            if lv.total == 1:
                continue
            inner = event.levels[depth + 1]
            inner_samples = self._step_history.get(inner.label)
            transition_samples = self._transition_history.get(lv.label)
            if not inner_samples:
                continue

            inner_step = median(inner_samples)
            outer_remaining = max(0, lv.total - lv.current)
            remaining_inner_in_current = max(0, inner.total - inner.current)
            current_outer_tail = remaining_inner_in_current * inner_step
            full_inner_pass = inner.total * inner_step
            transition = median(transition_samples) if transition_samples else 0.0
            eta[lv.label] = current_outer_tail + outer_remaining * (full_inner_pass + transition)

        return eta
