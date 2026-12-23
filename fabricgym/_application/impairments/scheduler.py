"""Match anchors on the event stream and decide when to fire and release."""

from __future__ import annotations

import heapq
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple, Optional

from fabricgym._domain.impairments.spec import LIFECYCLE_ANCHORS

if TYPE_CHECKING:
    from fabricgym._application.impairments.events import RunEvent
    from fabricgym._application.impairments.manager import ImpairmentManager
    from fabricgym._domain.impairments.spec import ImpairmentSpec


class _Pending(NamedTuple):
    due: int
    seq: int  # FIFO tie-break; also keeps heapq from comparing the fields below
    action: str  # "fire" | "release"
    name: str
    anchor: "Optional[RunEvent]"
    trial_epoch: Optional[int]  # the trial the anchor arrived in; None outside a trial
    scope_end: Optional[int] = None  # trial-end time, for a release that ends a scope
    cycle_index: Optional[int] = None  # a periodic fire's 1-based firing number


@dataclass
class _Cycle:
    """One periodic declaration's cycles over the run (docs/site/contributing/design/impairments.md#scope, #records).

    ``scope`` and ``stopped`` describe the latest cycle; ``firings`` and
    ``anchor_ignored`` accumulate across all of them.
    """

    scope: Optional[int] = None  # the latest cycle's trial epoch; None for a run-scoped one
    firings: int = 0
    stopped: Optional[str] = None  # "count_reached" | "scope_ended" | "action_failed"
    anchor_ignored: bool = False


class Scheduler:
    """Pure decision logic; a driver calls ``tick`` when ``next_due_ns`` arrives.

    Callable from the event-publishing thread and a driver thread at once. Queue
    state sits behind one short lock, so ``on_event`` never waits for an adapter
    action in flight. ``tick`` calls are serialized by a second lock, so two
    threads never act on the same due entry or race an overlap check; a ``tick``
    therefore waits for another thread's in-flight fire or release, unless it
    is called with ``blocking=False``, which skips instead.

    Because ``on_event`` does not wait, a ``trial_end`` can arrive while that
    trial's no-hold inject is still in flight. ``tick`` checks once ``fire()``
    returns: if the firing's trial has already ended, it releases at once and
    notes why on the record, so nothing stays held into the next trial. The
    session ticks blocking after a ``trial_end``, so the releases queued there
    run once any in-flight action finishes, before the next trial starts.

    Lock order: ``_tick_lock``, then the manager's action lock (inside
    ``fire``/``release``). ``_lock`` is only ever held briefly and never
    across a manager call, and the manager never calls back in here.

    A periodic trigger runs one cycle per anchor scope (a trial, or the run):
    it fires every ``period`` from the previous firing's scheduled time. Each
    repeat carries the first firing's trial epoch, so the cycle ends with its
    anchor's scope. A match while the cycle runs is ignored and flagged; a
    match after it stopped is recorded and warned in the same scope and starts
    a new cycle in a new one. A failed inject or restore stops it for the rest
    of the run: the target is in an unknown state.
    """

    _ENDED_IN_FLIGHT = (
        "was released as soon as it fired: its trial ended while the inject was in flight"
    )

    def __init__(self, specs: "list[ImpairmentSpec]", manager: "ImpairmentManager") -> None:
        self._specs = {s.name: s for s in specs if s.trigger is not None}
        self._mgr = manager
        self._lock = threading.Lock()
        self._tick_lock = threading.RLock()
        self._last_value: dict[str, Optional[int]] = dict.fromkeys(self._specs)
        self._pending: list[_Pending] = []
        self._seq = 0
        self._trial_epoch = 0
        self._in_trial = False
        # Names that already have a firing record (fired, failed or dropped), so
        # finish() only records the ones that never got one.
        self._fired: set[str] = set()
        self._release_at_trial_end: set[str] = set()
        self._last_trial_end_ns = 0
        self._cycles: dict[str, _Cycle] = {}

    def _push(
        self,
        due: int,
        action: str,
        name: str,
        anchor: "Optional[RunEvent]" = None,
        scope_end: Optional[int] = None,
        cycle_index: Optional[int] = None,
    ) -> None:
        self._seq += 1
        epoch = self._trial_epoch if self._in_trial else None
        heapq.heappush(
            self._pending,
            _Pending(due, self._seq, action, name, anchor, epoch, scope_end, cycle_index),
        )

    def _matches(self, spec: "ImpairmentSpec", event: "RunEvent") -> bool:
        assert spec.trigger is not None
        anchor = spec.trigger.anchor
        holds = all(event.levels.get(k) == v for k, v in anchor.match.items())
        if anchor.kind in LIFECYCLE_ANCHORS:
            return event.kind == anchor.kind and holds
        # Progress anchor. Lifecycle events never touch the de-dup state, so a
        # value re-emitted around them still counts as the same value.
        if event.kind != "progress":
            return False
        if not holds:
            self._last_value[spec.name] = None
            return False
        if anchor.kind not in event.levels:
            return False
        value = event.levels[anchor.kind]
        if value == self._last_value[spec.name]:
            return False
        self._last_value[spec.name] = value
        return True

    def on_event(self, event: "RunEvent") -> None:
        dropped: list[_Pending] = []
        after_cycle: list[tuple[str, str]] = []
        with self._lock:
            if event.kind == "trial_start":
                self._trial_epoch += 1
                self._in_trial = True
                for name in self._last_value:  # a new trial is a new instance
                    self._last_value[name] = None
            elif event.kind == "trial_end":
                for name in sorted(self._release_at_trial_end):
                    self._push(event.observed_ns, "release", name, scope_end=event.observed_ns)
                self._release_at_trial_end.clear()
                self._cut_trial_holds(event.observed_ns)
                self._last_trial_end_ns = event.observed_ns
                dropped = self._drop_trial_fires()
                self._in_trial = False
            for spec in self._specs.values():
                if not self._matches(spec, event):
                    continue
                assert spec.trigger is not None
                if spec.trigger.period is not None:
                    decision = self._start_cycle(spec.name)
                    if decision == "after_stop":
                        stopped = self._cycles[spec.name].stopped
                        assert stopped is not None
                        after_cycle.append((spec.name, stopped))
                    if decision != "start":
                        continue
                due = event.observed_ns + int(spec.trigger.offset * 1e9)
                index = 1 if spec.trigger.period is not None else None
                self._push(due, "fire", spec.name, event, cycle_index=index)
            self._fired.update(p.name for p in dropped)
        for p in dropped:
            self._mgr.record_not_fired(p.name, anchor=p.anchor)
        for name, stopped in after_cycle:
            self._mgr.record_after_cycle(name, event, stopped)

    def _start_cycle(self, name: str) -> str:
        """What a periodic trigger's match does (lock held by the caller).

        One cycle per anchor scope (docs/site/contributing/design/impairments.md#scope). ``"start"``: a new cycle, the first in
        its scope. ``"ignore"``: a match while the cycle runs (flagged once in
        the summary), or any match after a failed action, which stops it for
        the rest of the run. ``"after_stop"``: the cycle already stopped in
        this scope; the caller records and warns, since validation lets this
        happen only when an outer level repeats the anchor's value.
        """
        scope = self._trial_epoch if self._in_trial else None
        cycle = self._cycles.get(name)
        if cycle is None:
            self._cycles[name] = _Cycle(scope=scope)
            return "start"
        if cycle.stopped is None:
            cycle.anchor_ignored = True
            return "ignore"
        if cycle.stopped == "action_failed":
            return "ignore"
        if cycle.scope == scope:
            return "after_stop"
        cycle.scope, cycle.stopped = scope, None
        return "start"

    def _cut_trial_holds(self, end_ns: int) -> None:
        """Bring this trial's not-yet-due hold releases forward to its end (docs/site/contributing/design/impairments.md#scope)."""
        if not self._in_trial:
            return
        keep: list[_Pending] = []
        for p in self._pending:
            if p.action == "release" and p.trial_epoch == self._trial_epoch and p.due > end_ns:
                self._seq += 1
                keep.append(p._replace(due=end_ns, seq=self._seq, scope_end=end_ns))
            else:
                keep.append(p)
        heapq.heapify(keep)
        self._pending = keep

    def _drop_trial_fires(self) -> list[_Pending]:
        """Remove fires anchored in the ending trial; a firing never outlives its scope.

        Returns the ones to record as not fired. A cycle's pending repeat is
        dropped quietly (docs/site/contributing/design/impairments.md#lifecycle). Every cycle of this trial stops as
        ``scope_ended`` here, including one whose inject is in flight, so its
        completion can never touch the next trial's cycle.
        """
        if not self._in_trial:
            return []
        keep: list[_Pending] = []
        dropped: list[_Pending] = []
        for p in self._pending:
            in_this_trial = p.trial_epoch == self._trial_epoch
            if p.action == "fire" and in_this_trial:
                dropped.append(p)
            else:
                keep.append(p)
        heapq.heapify(keep)
        self._pending = keep
        for name, cycle in self._cycles.items():
            if cycle.stopped is None and cycle.scope == self._trial_epoch:
                self._stop_cycle(name, "scope_ended")
        return sorted(p for p in dropped if not _is_repeat(p))

    def _stop_cycle(self, name: str, reason: str) -> None:
        """Mark a cycle stopped and drop its pending fires (lock held by the caller).

        ``action_failed`` overrides any earlier reason: it is what keeps a
        later scope from starting a cycle on a target in an unknown state.
        """
        cycle = self._cycles.get(name)
        if cycle is None or (cycle.stopped is not None and reason != "action_failed"):
            return
        cycle.stopped = reason
        self._pending = [p for p in self._pending if not (p.action == "fire" and p.name == name)]
        heapq.heapify(self._pending)

    def _periodic_names(self) -> list[str]:
        return [n for n, s in self._specs.items() if s.trigger and s.trigger.period is not None]

    def cycles(self) -> dict[str, dict[str, object]]:
        """Every periodic declaration's summary for ``impairments.json`` (docs/site/contributing/design/impairments.md#records).

        One whose anchor has not arrived reads ``firings: 0`` and, until
        ``finish()``, ``stopped: None`` like a running cycle.
        """
        with self._lock:
            summary: dict[str, dict[str, object]] = {}
            for name in self._periodic_names():
                c = self._cycles.get(name) or _Cycle()
                summary[name] = {
                    "firings": c.firings,
                    "stopped": c.stopped,
                    "anchor_ignored_while_cycling": c.anchor_ignored,
                }
            return summary

    def next_due_ns(self) -> Optional[int]:
        with self._lock:
            return self._pending[0].due if self._pending else None

    def tick(self, now_ns: int, *, blocking: bool = True) -> bool:
        """Fire and release everything due by ``now_ns``, in due order.

        With ``blocking=False``, return False at once instead of waiting when
        another thread's tick is in flight; that tick (or the driver's next one)
        handles whatever is due. Returns True when this call ran.
        """
        if not self._tick_lock.acquire(blocking=blocking):
            return False
        try:
            self._tick(now_ns)
        finally:
            self._tick_lock.release()
        return True

    def _tick(self, now_ns: int) -> None:
        while True:
            with self._lock:
                if not self._pending or self._pending[0].due > now_ns:
                    return
                p = heapq.heappop(self._pending)
                if p.action == "fire":
                    self._fired.add(p.name)  # before fire(): a failed inject is recorded once
            if p.action == "release":
                try:
                    self._mgr.release(p.name, scope_end_ns=p.scope_end)
                except Exception:
                    with self._lock:
                        self._stop_cycle(p.name, "action_failed")
                    raise
                continue
            if self._mgr.is_held(p.name):
                assert p.anchor is not None
                self._mgr.record_skip(p.name, p.anchor)
                continue
            trigger = self._specs[p.name].trigger
            assert trigger is not None
            cycle = (
                {"index": p.cycle_index, "period_s": trigger.period}
                if p.cycle_index is not None and trigger.period is not None
                else None
            )
            try:
                self._mgr.fire(p.name, anchor=p.anchor, scheduled_ns=p.due, cycle=cycle)
            except Exception:
                with self._lock:
                    self._stop_cycle(p.name, "action_failed")
                raise
            trial_over = False
            with self._lock:
                in_its_trial = p.trial_epoch == self._trial_epoch and self._in_trial
                if p.trial_epoch is not None and not in_its_trial:
                    trial_over = True  # its trial_end arrived while fire() was running
                elif trigger.hold is not None:
                    # From the scheduled time, so a late fire doesn't stretch the window.
                    # Stamped with the anchor's own epoch, not the scheduler's current
                    # state: a run-anchored firing is not cut short by a trial's end.
                    self._seq += 1
                    heapq.heappush(
                        self._pending,
                        _Pending(
                            p.due + int(trigger.hold * 1e9),
                            self._seq,
                            "release",
                            p.name,
                            None,
                            p.trial_epoch,
                        ),
                    )
                elif p.trial_epoch is not None:
                    self._release_at_trial_end.add(p.name)
                # else: anchored outside any trial, no hold: held until close() (run end)
                if p.cycle_index is not None and trigger.period is not None:
                    self._next_in_cycle(p, trigger.period, trigger.count)
            if trial_over:
                self._mgr.release(
                    p.name, note=self._ENDED_IN_FLIGHT, scope_end_ns=self._last_trial_end_ns
                )

    def _next_in_cycle(self, p: _Pending, period: float, count: Optional[int]) -> None:
        """After a periodic firing: queue the next one, or stop (lock held by the caller).

        The repeat is due one period after this firing's *scheduled* time, so a
        late actuation doesn't drift the cycle, and it carries this firing's
        trial epoch rather than the current one, so the cycle ends with its
        anchor's scope whatever trial is running when it is queued.
        """
        assert p.cycle_index is not None
        c = self._cycles[p.name]
        c.firings += 1
        if c.stopped is not None or c.scope != p.trial_epoch:
            return  # its trial ended while this inject was in flight
        if count is not None and p.cycle_index >= count:
            c.stopped = "count_reached"
        else:
            self._seq += 1
            heapq.heappush(
                self._pending,
                _Pending(
                    p.due + int(period * 1e9),
                    self._seq,
                    "fire",
                    p.name,
                    p.anchor,
                    p.trial_epoch,
                    None,
                    p.cycle_index + 1,
                ),
            )

    def finish(self) -> None:
        """Record not-fired for fires still waiting and for triggers that never matched.

        A cycle still running, or never started, ends here (``scope_ended``); a pending repeat is
        dropped without a record."""
        with self._lock:
            for name in self._periodic_names():  # an anchor that never arrived ends here too
                self._cycles.setdefault(name, _Cycle())
            for c in self._cycles.values():
                if c.stopped is None:
                    c.stopped = "scope_ended"
            waiting = sorted(p for p in self._pending if p.action == "fire" and not _is_repeat(p))
            self._pending = [p for p in self._pending if p.action != "fire"]
            heapq.heapify(self._pending)
            missed = [n for n in self._specs if n not in self._fired]
            self._fired.update(self._specs)
        for p in waiting:  # every anchor that arrived but was never due
            self._mgr.record_not_fired(p.name, anchor=p.anchor)
        waiting_names = {p.name for p in waiting}
        for name in missed:  # never matched at all
            if name not in waiting_names:
                self._mgr.record_not_fired(name)


def _is_repeat(p: _Pending) -> bool:
    """A cycle's second or later firing: dropped at its scope's end without a record."""
    return p.cycle_index is not None and p.cycle_index > 1
