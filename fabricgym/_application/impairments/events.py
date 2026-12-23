"""One in-run stream of lifecycle and progress events that triggers anchor on."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Optional

if TYPE_CHECKING:
    from fabricgym._application.impairments.clock import Clock
    from fabricgym.workloads import ProgressEvent

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunEvent:
    kind: str
    levels: dict[str, int] = field(default_factory=dict)
    observed_ns: int = 0


class RunEventStream:
    def __init__(self, clock: "Clock") -> None:
        self._clock = clock
        self._subscribers: list[Callable[[RunEvent], None]] = []

    def subscribe(self, fn: Callable[[RunEvent], None]) -> None:
        self._subscribers.append(fn)

    def _publish(self, event: RunEvent) -> None:
        for fn in self._subscribers:
            try:
                fn(event)
            except Exception:  # a subscriber must never break the workload
                logger.exception("run_event_subscriber_failed")

    def publish_lifecycle(self, kind: str, trial: Optional[int] = None) -> None:
        levels = {} if trial is None else {"trial": trial}
        self._publish(RunEvent(kind, levels, self._clock.now_ns()))

    def publish_progress(self, event: "ProgressEvent") -> None:
        levels = {lv.label: lv.current for lv in event.levels}
        self._publish(RunEvent("progress", levels, self._clock.now_ns()))

    def tee(self, progress: Callable[["ProgressEvent"], None]) -> Callable[["ProgressEvent"], None]:
        def both(event: "ProgressEvent") -> None:
            progress(event)
            self.publish_progress(event)

        return both
