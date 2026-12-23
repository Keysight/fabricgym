"""The only caller of adapters: ledger first, then act, and keep records."""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as futures_wait
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional

from fabricgym._application.impairments.ledger import LedgerEntry
from fabricgym._domain.impairments.registry import ActionFailed

if TYPE_CHECKING:
    from fabricgym._application.impairments.clock import Clock
    from fabricgym._application.impairments.events import RunEvent
    from fabricgym._application.impairments.ledger import Ledger, Owner
    from fabricgym._domain.impairments.registry import (
        ActionRecord,
        Impairment,
        ImpairmentDefinition,
    )
    from fabricgym._domain.impairments.spec import ImpairmentSpec

logger = logging.getLogger(__name__)


class ImpairmentError(RuntimeError):
    """An impairment action failed; the message says what to do next.

    Since: v1.0.0
    """


# The step a record's ``error`` names first, as ``"<step>: <detail>"``. Readers
# (the span status) go through ``FiringRecord.inject_attempted``, never the text.
PREPARE_FAILED = "prepare"
LEDGER_FAILED = "ledger"
INJECT_FAILED = "inject"
INJECT_INTERRUPTED = "inject interrupted"
RESTORE_FAILED = "restore"
# A batch member that was never injected because another member's prepare or
# ledger write failed first.
NOT_INJECTED = "not injected"

_TOUCHED_FABRIC = (INJECT_FAILED, INJECT_INTERRUPTED)


def _failed_at(step: str, detail: object) -> str:
    return f"{step}: {detail}"


@dataclass
class FiringRecord:
    """One firing, skip or miss of one impairment, as written to ``impairments.json``.

    ``fired`` means the inject succeeded. A failed inject is ``fired=False``
    with ``error`` set; it fails the run rather than raising a warning.
    """

    name: str
    fired: bool = True
    anchor: Optional[dict[str, Any]] = None
    scheduled_ns: Optional[int] = None
    inject: Optional[dict[str, Any]] = None
    restore: Optional[dict[str, Any]] = None
    verify: Optional[dict[str, Any]] = None
    deviation_ns: Optional[int] = None
    outside_window: bool = False
    skipped_overlap: bool = False
    # A periodic trigger's anchor matched again in the scope where its cycle
    # had stopped; the stop reason. One cycle per scope, so it did not fire.
    skipped_after_cycle: Optional[str] = None
    error: Optional[str] = None
    note: Optional[str] = None
    """Anything unusual about how this firing ran that is not an error."""
    cut_short: bool = False
    """Released at its scope's end before its hold expired (docs/site/contributing/design/impairments.md#scope)."""
    achieved_hold_s: Optional[float] = None
    next_scope_wait_ns: Optional[int] = None
    """How long the next scope (trial) waited for this firing's scope-end release."""
    cycle: Optional[dict[str, Any]] = None
    """A periodic firing's ``index`` (1-based) and ``period_s``, plus ``gap_overrun``
    and ``gap_s`` when the previous restore and verify ran past its slot (docs/site/contributing/design/impairments.md#triggers)."""
    audit: Optional[dict[str, Any]] = None
    """What the adapter's close-time telemetry audit returned; None when it did not run."""
    batch: Optional[dict[str, Any]] = None
    """Set when this firing was one of several fired together (``fire_many``): the
    batch's ``id``, shared by every member's record, and its ``names`` in order."""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def inject_attempted(self) -> bool:
        """Not fired, but the inject ran and raised (or was interrupted).

        Such a firing may have touched the fabric before its restore. A
        ``prepare`` or ``ledger`` failure stops before the inject, so it
        changed nothing.
        """
        if self.fired or not self.error:
            return False
        return self.error.split(": ", 1)[0] in _TOUCHED_FABRIC


def _partial(exc: Exception) -> Optional[dict[str, Any]]:
    """The per-target record a failed action carries (``ActionFailed``), else None."""
    return exc.record.to_dict() if isinstance(exc, ActionFailed) else None


_MAX_WORKERS = 16
"""Most device calls one batch runs at once."""


@dataclass
class _Outcome:
    """What one call in a batch returned, or what it raised."""

    value: Any = None
    exc: Optional[BaseException] = None


def _call(fn: Callable[[str], Any], name: str) -> _Outcome:
    try:
        return _Outcome(value=fn(name))
    except BaseException as exc:  # noqa: BLE001 - the caller re-raises interrupts
        return _Outcome(exc=exc)


def _each(
    fn: Callable[[str], Any], names: Sequence[str]
) -> tuple[dict[str, _Outcome], Optional[BaseException]]:
    """``fn(name)`` for every name, concurrently when there is more than one.

    Returns once every call has finished, with each name's outcome and the
    first interrupt raised in this thread while it waited. An interrupt never
    returns early: a device call still in flight when the caller gives up the
    action lock could race ``close()``'s restore of the same impairment. A
    name whose call was never started (interrupted while submitting) gets
    that interrupt as its outcome.
    """
    if len(names) == 1:
        return {names[0]: _call(fn, names[0])}, None
    futures: dict[str, Future[_Outcome]] = {}
    interrupt: Optional[BaseException] = None
    with ThreadPoolExecutor(
        max_workers=min(len(names), _MAX_WORKERS), thread_name_prefix="impairment"
    ) as pool:
        for name in names:
            try:
                futures[name] = pool.submit(_call, fn, name)
            except BaseException as exc:  # noqa: BLE001 - returned to the caller
                interrupt = exc
                break
        while True:
            try:
                futures_wait(list(futures.values()))
                break
            except BaseException as exc:  # noqa: BLE001 - returned to the caller
                interrupt = interrupt or exc
    outcomes = {n: f.result() for n, f in futures.items()}
    for name in names:
        outcomes.setdefault(name, _Outcome(exc=interrupt))
    return outcomes, interrupt


def _first_interrupt(
    outcomes: dict[str, _Outcome], waiting: Optional[BaseException]
) -> Optional[BaseException]:
    """The interrupt to re-raise: the waiting thread's, else the first a call raised."""
    if waiting is not None:
        return waiting
    return next(
        (
            o.exc
            for o in outcomes.values()
            if o.exc is not None and not isinstance(o.exc, Exception)
        ),
        None,
    )


def _label(names: Sequence[str]) -> str:
    if len(names) == 1:
        return f"impairment '{names[0]}'"
    return "impairments " + ", ".join(f"'{n}'" for n in names)


def _anchor_dict(anchor: "Optional[RunEvent]") -> Optional[dict[str, Any]]:
    if anchor is None:
        return None
    return {"kind": anchor.kind, "levels": dict(anchor.levels), "observed_ns": anchor.observed_ns}


class ImpairmentManager:
    """Fires and releases impairments, keeping the ledger ahead of every change.

    Actions take one re-entrant lock, held across the adapter call, so the
    manager can be called from the event-publishing thread and a driver thread
    at once. The record list has its own short lock: recording a skip or a miss,
    and reading records or warnings, never waits behind an inject in flight.

    ``fire_many`` and ``release_many`` take that lock once for the whole batch
    and run the adapters' device calls on a bounded thread pool, so several
    impairments change the fabric together. The pool threads never take the
    lock; everything that reads or changes the manager's state beyond one
    name's own ``_held`` entry runs on the calling thread
    (docs/site/contributing/design/impairments.md#batches).
    """

    def __init__(
        self,
        specs: "list[ImpairmentSpec]",
        definitions: "dict[str, ImpairmentDefinition]",
        adapters: "dict[str, Impairment]",
        ledger: "Ledger",
        owner: "Owner",
        clock: "Clock",
        on_fire_failed: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        """``on_fire_failed(name, message)`` is called once per failed ``fire()``.

        It runs on the firing thread with the action lock held, after the
        failed inject's restore, with the message the ``ImpairmentError`` it
        precedes carries. It must return promptly and never call back into the
        manager; an exception from it is logged, never raised.
        """
        self._specs = {s.name: s for s in specs}
        self._defs = definitions
        self._adapters = adapters
        self._ledger = ledger
        self._owner = owner
        self._clock = clock
        self._on_fire_failed = on_fire_failed
        self._lock = threading.RLock()
        self._records_lock = threading.Lock()
        self._held: dict[str, FiringRecord] = {}
        self._records: list[FiringRecord] = []
        self._closed = False

    def _append(self, rec: FiringRecord) -> None:
        with self._records_lock:
            self._records.append(rec)

    def is_held(self, name: str) -> bool:
        with self._lock:
            return name in self._held

    def held(self) -> list[str]:
        with self._lock:
            return list(self._held)

    def records(self) -> list[FiringRecord]:
        with self._records_lock:
            return list(self._records)

    def adapter(self, name: str) -> "Impairment":
        return self._adapters[name]

    def _fire_failed(self, name: str, message: str) -> ImpairmentError:
        """Tell ``on_fire_failed``, then return the error for the caller to raise."""
        if self._on_fire_failed is not None:
            try:
                self._on_fire_failed(name, message)
            except Exception:  # noqa: BLE001 - the fire's own error is the one that matters
                logger.exception("impairment_fire_failed_hook_failed")
        return ImpairmentError(message)

    def warning_lines(self) -> list[str]:
        """One readable line per skipped, missed or out-of-window firing, and per fired dead-man."""
        records = self.records()
        lines: list[str] = []
        for r in records:
            if r.skipped_overlap:
                lines.append(f"impairment {r.name} skipped a firing: still held from the last one")
            elif r.skipped_after_cycle:
                lines.append(
                    f"impairment {r.name} matched its anchor again after its cycle stopped "
                    f"({r.skipped_after_cycle}): a periodic trigger runs one cycle per scope, "
                    "so this match did not fire"
                )
            elif not r.fired and r.error is None:
                why = (
                    "its anchor did not arrive"
                    if r.anchor is None
                    else "its trial or the run ended before it was due"
                )
                lines.append(f"impairment {r.name} never fired: {why}")
            elif r.outside_window and r.deviation_ns is not None:
                trigger = self._specs[r.name].trigger
                tol = f"; tolerance {trigger.tolerance * 1e3:.0f} ms" if trigger else ""
                lines.append(
                    f"impairment {r.name} fired {abs(r.deviation_ns) / 1e6:.0f} ms "
                    f"{'after' if r.deviation_ns >= 0 else 'before'} its scheduled time{tol}"
                )
            if r.cut_short and r.achieved_hold_s is not None:
                trigger = self._specs[r.name].trigger
                hold = trigger.hold if trigger and trigger.hold else 0.0
                line = (
                    f"impairment {r.name} was cut short after {r.achieved_hold_s:.1f} s of its "
                    f"{hold:g} s hold: its {'trial' if r.next_scope_wait_ns is not None else 'run'} ended"
                )
                if r.next_scope_wait_ns:
                    line += f"; the next trial waited {r.next_scope_wait_ns / 1e9:.1f} s for its restore"
                lines.append(line)
            if r.cycle and r.cycle.get("gap_overrun"):
                trigger = self._specs[r.name].trigger
                declared = (
                    trigger.period - trigger.hold
                    if trigger and trigger.period and trigger.hold
                    else 0.0
                )
                lines.append(
                    f"impairment {r.name} (cycle_gap_overrun): the gap before firing "
                    f"{r.cycle['index']} was {r.cycle['gap_s']:.1f} s, not the declared "
                    f"{declared:g} s: restore and verify ran past the next firing's slot"
                )
            if r.note:
                lines.append(f"impairment {r.name} {r.note}")
            for target, result in sorted(((r.restore or {}).get("per_target") or {}).items()):
                if "deadman_fired" in str(result.get("detail", "")):
                    lines.append(
                        f"impairment {r.name} on {target}: the host-side dead-man restore fired "
                        "before the run restored it, so the real impairment window was shorter "
                        "than declared"
                    )
        return lines

    def record_skip(self, name: str, anchor: "RunEvent") -> None:
        logger.warning("impairment_skipped_overlap", extra={"impairment": name})
        self._append(
            FiringRecord(name=name, fired=False, anchor=_anchor_dict(anchor), skipped_overlap=True)
        )

    def record_after_cycle(self, name: str, anchor: "RunEvent", stopped: str) -> None:
        logger.warning("impairment_anchor_after_cycle", extra={"impairment": name})
        self._append(
            FiringRecord(
                name=name, fired=False, anchor=_anchor_dict(anchor), skipped_after_cycle=stopped
            )
        )

    def record_not_fired(self, name: str, *, anchor: "Optional[RunEvent]" = None) -> None:
        """Record a trigger that never fired; ``anchor`` if it arrived but was never due."""
        logger.warning("impairment_not_fired", extra={"impairment": name})
        self._append(FiringRecord(name=name, fired=False, anchor=_anchor_dict(anchor)))

    def fire(
        self,
        name: str,
        *,
        anchor: "Optional[RunEvent]" = None,
        scheduled_ns: Optional[int] = None,
        cycle: Optional[dict[str, Any]] = None,
    ) -> None:
        """prepare, write the ledger entry, then inject; restore if inject raises.

        ``cycle`` marks a periodic firing (``index``, ``period_s``); a repeat
        that starts after its slot because the previous restore and verify ran
        long is marked ``gap_overrun``.

        The name is held from just before ``inject()``, so an interrupt
        (KeyboardInterrupt, SystemExit) inside it leaves the entry for
        ``close()`` to restore. After ``close()`` this raises.
        """
        self._fire([name], anchor=anchor, scheduled_ns=scheduled_ns, cycle=cycle)

    def fire_many(
        self,
        names: Sequence[str],
        *,
        anchor: "Optional[RunEvent]" = None,
        scheduled_ns: Optional[int] = None,
    ) -> None:
        """Fire several impairments together: one lock, concurrent device calls.

        Every name is checked first (not closed, not held, not listed twice),
        then every ``prepare()`` runs at once, the ledger entries are written
        one by one, every name is held, and every ``inject()`` runs at once.
        A prepare or ledger failure injects nothing and leaves no entry this
        batch wrote. A failed inject restores only that impairment; the
        others stay held. Either way one ``ImpairmentError`` names every
        failure, after ``on_fire_failed`` has been called once per failed
        name. An interrupt leaves every held name for ``close()``.

        One name behaves exactly like ``fire()``; no names does nothing.
        """
        names = list(names)
        if names:
            self._fire(names, anchor=anchor, scheduled_ns=scheduled_ns, cycle=None)

    def _fire(
        self,
        names: list[str],
        *,
        anchor: "Optional[RunEvent]",
        scheduled_ns: Optional[int],
        cycle: Optional[dict[str, Any]],
    ) -> None:
        with self._lock:
            self._check_fireable(names)
            batch_id = uuid.uuid4().hex[:12] if len(names) > 1 else None
            recs = {
                n: FiringRecord(
                    name=n,
                    anchor=_anchor_dict(anchor),
                    scheduled_ns=scheduled_ns,
                    cycle=dict(cycle) if cycle else None,
                    batch={"id": batch_id, "names": list(names)} if batch_id else None,
                )
                for n in names
            }
            restore_specs = self._prepare_all(recs)
            self._write_ledger_all(recs, restore_specs)
            for rec in recs.values():
                rec.fired = False  # until inject() returns
                self._append(rec)
                self._held[rec.name] = rec
            self._inject_all(recs, scheduled_ns)

    def _check_fireable(self, names: list[str]) -> None:
        """Refuse the whole batch before any adapter call."""
        if self._closed:
            raise ImpairmentError(f"{_label(names)} not injected: the run's impairments are closed")
        seen: set[str] = set()
        for name in names:
            if name in seen:
                raise ImpairmentError(f"impairment '{name}' is listed twice in one batch")
            seen.add(name)
            if name in self._held:
                raise ImpairmentError(
                    f"impairment '{name}' is already held; restore it before injecting it again"
                )
            if name not in self._adapters:  # as fire() always has: a KeyError, before anything
                raise KeyError(name)

    def _raise_fire_failed(self, failures: list[tuple[str, str, BaseException]]) -> None:
        """Call ``on_fire_failed`` per failure, then raise one error naming them all."""
        errors = [self._fire_failed(name, message) for name, message, _exc in failures]
        error = errors[0] if len(errors) == 1 else ImpairmentError("; ".join(map(str, errors)))
        raise error from failures[0][2]

    def _abort_before_inject(self, recs: dict[str, FiringRecord], errors: dict[str, str]) -> None:
        """Record a batch that injected nothing: each failure, and every other member."""
        failed = [n for n in recs if n in errors]
        for name, rec in recs.items():
            rec.fired = False
            rec.error = errors.get(name) or _failed_at(
                NOT_INJECTED, f"{_label(failed)} failed before the batch injected"
            )
            self._append(rec)

    def _prepare_all(self, recs: dict[str, FiringRecord]) -> dict[str, dict[str, Any]]:
        """Every adapter's ``prepare()`` and ``restore_spec()``; read-only, so nothing to undo."""

        def prepare_one(name: str) -> dict[str, Any]:
            adapter = self._adapters[name]
            prepare: Optional[Callable[[], None]] = getattr(adapter, "prepare", None)
            if prepare is not None:
                prepare()
            return adapter.restore_spec()

        names = list(recs)
        outcomes, waiting = _each(prepare_one, names)
        interrupt = _first_interrupt(outcomes, waiting)
        if interrupt is not None:
            raise interrupt  # nothing written or held yet
        failed = {n: o.exc for n, o in outcomes.items() if o.exc is not None}
        if failed:
            self._abort_before_inject(
                recs, {n: _failed_at(PREPARE_FAILED, exc) for n, exc in failed.items()}
            )
            self._raise_fire_failed(
                [(n, f"impairment '{n}' prepare failed: {exc}", exc) for n, exc in failed.items()]
            )
        return {n: o.value for n, o in outcomes.items()}

    def _write_ledger_all(
        self, recs: dict[str, FiringRecord], restore_specs: dict[str, dict[str, Any]]
    ) -> None:
        """One entry per name, in order; on a failure, remove the ones this batch wrote."""
        written: list[str] = []
        for name in recs:
            # An interrupt after add() wrote its entry but before it returned leaves
            # that entry unlisted in ``written``: it stays on disk for a name never
            # injected, and the next run's preflight sends it to ``recover``.
            try:
                self._ledger.add(
                    LedgerEntry(
                        name=name,
                        kind=self._defs[name].qualified_name,
                        restore_spec=restore_specs[name],
                        injected_ns=self._clock.now_ns(),
                        owner=self._owner,
                    )
                )
            except BaseException as exc:  # stale same-name entry, disk error: nothing changed yet
                leftover = self._remove_entries(written)
                if not isinstance(exc, Exception):
                    raise
                self._abort_before_inject(recs, {name: _failed_at(LEDGER_FAILED, exc)})
                message = (
                    f"impairment '{name}' not injected: its ledger entry could not be written "
                    f"({exc})"
                )
                if len(recs) > 1:
                    message += f"; so none of {_label(list(recs))} was injected"
                if leftover:
                    message += (
                        f"; the entries already written for {_label(leftover)} could not be "
                        f"removed from {self._ledger.path}: run fabricgym impairments recover "
                        f"{self._ledger.fabric_name}"
                    )
                self._raise_fire_failed([(name, message, exc)])
            written.append(name)

    def _remove_entries(self, names: list[str]) -> list[str]:
        """Remove entries for impairments never injected; return the ones that stayed."""
        leftover: list[str] = []
        for name in names:
            try:
                self._ledger.remove(name)
            except Exception:  # noqa: BLE001 - reported by the caller
                logger.exception("impairment_ledger_cleanup_failed", extra={"impairment": name})
                leftover.append(name)
        return leftover

    def _inject_all(self, recs: dict[str, FiringRecord], scheduled_ns: Optional[int]) -> None:
        """Every ``inject()`` at once; then restore only the ones that raised."""
        names = list(recs)
        outcomes, waiting = _each(lambda n: self._adapters[n].inject(), names)
        failed: list[str] = []
        for name in names:
            rec, outcome = recs[name], outcomes[name]
            if outcome.exc is None:
                self._record_injected(rec, outcome.value, scheduled_ns)
            elif isinstance(outcome.exc, Exception):
                rec.error = _failed_at(INJECT_FAILED, outcome.exc)
                rec.inject = _partial(outcome.exc)
                failed.append(name)
            else:  # interrupted: stays held so close() restores it
                rec.error = _failed_at(INJECT_INTERRUPTED, type(outcome.exc).__name__)
        interrupt = _first_interrupt(outcomes, waiting)
        if interrupt is not None:
            raise interrupt  # every name stays held, a failed one too: close() restores them
        if not failed:
            return
        restores, waiting = _each(self._restore, failed)
        interrupt = _first_interrupt(restores, waiting)
        if interrupt is not None:
            self._log_restore_errors(failed, restores)
            raise interrupt  # an interrupted restore keeps its name held (_restore)
        if len(names) == 1:
            cleared = restores[names[0]].exc
            if cleared is not None:  # restored, but the ledger clear raised: as fire() always has
                cleared.__context__ = outcomes[names[0]].exc
                raise cleared
        failures: list[tuple[str, str, BaseException]] = []
        for name in failed:
            exc = outcomes[name].exc
            assert exc is not None
            restore_error = restores[name].value
            cleared = restores[name].exc
            if restore_error:
                detail = f"; restore after failed inject also failed: {restore_error}"
            elif cleared is not None:
                detail = "; restore after failed inject " + self._not_cleared(name, cleared)
            else:
                detail = ""
            failures.append((name, f"impairment '{name}' inject failed: {exc}{detail}", exc))
        self._raise_fire_failed(failures)

    def _record_injected(
        self, rec: FiringRecord, done: "ActionRecord", scheduled_ns: Optional[int]
    ) -> None:
        name = rec.name
        rec.fired = True
        rec.inject = done.to_dict()
        if rec.cycle and rec.cycle["index"] > 1 and scheduled_ns is not None:
            prev = next(
                (
                    r
                    for r in reversed(self.records())
                    if r is not rec and r.name == name and r.cycle and r.verify
                ),
                None,
            )
            if prev and prev.verify and prev.verify["completed_ns"] > scheduled_ns:
                rec.cycle["gap_overrun"] = True
                rec.cycle["gap_s"] = (done.started_ns - prev.verify["completed_ns"]) / 1e9
        if scheduled_ns is not None:
            rec.deviation_ns = done.completed_ns - scheduled_ns
            spec = self._specs[name]
            tol = spec.trigger.tolerance if spec.trigger else None
            if tol is not None and abs(rec.deviation_ns) > tol * 1e9:
                rec.outside_window = True
                logger.warning(
                    "impairment_outside_window",
                    extra={"impairment": name, "deviation_ns": rec.deviation_ns},
                )

    def _not_cleared(self, name: str, exc: BaseException) -> str:
        return (
            f"succeeded, but its ledger entry could not be cleared ({exc}); it stays in "
            f"{self._ledger.path}: run fabricgym impairments recover {self._ledger.fabric_name}"
        )

    def _restore_errors(self, names: list[str], outcomes: dict[str, _Outcome]) -> list[str]:
        """One message per failed ``_restore``: its returned error, or a ledger clear that raised."""
        errors: list[str] = []
        for name in names:
            outcome = outcomes[name]
            if outcome.value:
                errors.append(outcome.value)
            elif isinstance(outcome.exc, Exception):  # only the ledger clear raises past _restore
                errors.append(
                    f"impairment '{name}' was restored, but its ledger entry could not be "
                    f"cleared ({outcome.exc}); it stays in {self._ledger.path}: run fabricgym "
                    f"impairments recover {self._ledger.fabric_name}"
                )
        return errors

    def _log_restore_errors(self, names: list[str], outcomes: dict[str, _Outcome]) -> None:
        """Before an interrupt is re-raised over them, so the failures are not lost."""
        for e in self._restore_errors(names, outcomes):
            logger.error("impairment_restore_failed", extra={"detail": e})

    def _restore(self, name: str) -> Optional[str]:
        """Restore and verify; clear the ledger entry only when both succeed.

        A batch runs this on pool threads, one name each: it touches only
        that name's ``_held`` key and the ledger (which locks itself), so
        concurrent calls for different names cannot interfere.
        """
        rec = self._held.pop(name)
        adapter = self._adapters[name]
        step = "restore"
        try:
            rec.restore = adapter.restore().to_dict()
            step = "verify"
            rec.verify = adapter.verify().to_dict()
        except BaseException as exc:
            if not isinstance(exc, Exception):  # interrupted: still held, entry kept
                self._held[name] = rec
                raise
            setattr(rec, step, _partial(exc))
            rec.error = (rec.error + "; " if rec.error else "") + _failed_at(RESTORE_FAILED, exc)
            return (
                f"impairment '{name}' restore failed ({exc}); its ledger entry is kept at "
                f"{self._ledger.path}. Fix the target, then run: fabricgym impairments recover "
                f"{self._ledger.fabric_name}"
            )
        self._ledger.remove(name)
        return None

    def _mark_cut_short(self, rec: FiringRecord) -> None:
        """At a scope's end: a held firing whose hold has not expired is cut short."""
        spec = self._specs[rec.name]
        hold = spec.trigger.hold if spec.trigger else None
        if hold is None or rec.scheduled_ns is None or not rec.inject:
            return
        now = self._clock.now_ns()
        if now < rec.scheduled_ns + int(hold * 1e9):
            rec.cut_short = True
            rec.achieved_hold_s = (now - rec.inject["completed_ns"]) / 1e9

    def release(
        self, name: str, *, note: Optional[str] = None, scope_end_ns: Optional[int] = None
    ) -> None:
        """Restore and verify ``name`` if held; ``note`` is kept on its record.

        ``scope_end_ns`` marks a release at a trial's end: a held firing is
        then cut short, and the wait until the next trial can start is recorded."""
        self.release_many([name], note=note, scope_end_ns=scope_end_ns)

    def release_many(
        self,
        names: Sequence[str],
        *,
        note: Optional[str] = None,
        scope_end_ns: Optional[int] = None,
    ) -> None:
        """``release()`` for several names under one lock, their restores run at once.

        Names not held are skipped. Each ledger entry is cleared only when its
        own restore and verify succeed; once every restore has finished, one
        ``ImpairmentError`` names every failure. One name behaves exactly like
        ``release()``.
        """
        with self._lock:
            held = [n for n in dict.fromkeys(names) if n in self._held]
            if not held:
                return
            recs = {n: self._held[n] for n in held}
            for rec in recs.values():
                if note:
                    rec.note = note
                if scope_end_ns is not None:
                    self._mark_cut_short(rec)
            outcomes, waiting = _each(self._restore, held)
            interrupt = _first_interrupt(outcomes, waiting)
            if interrupt is not None:
                self._log_restore_errors(held, outcomes)
                raise interrupt  # an interrupted restore keeps its name held (_restore)
            cleared = outcomes[held[0]].exc
            if len(held) == 1 and cleared is not None:
                raise cleared  # restored, but the ledger clear raised: as release() always has
            if scope_end_ns is not None:
                now = self._clock.now_ns()
                for rec in recs.values():
                    rec.next_scope_wait_ns = now - scope_end_ns
            errors = self._restore_errors(held, outcomes)
            if errors:
                raise ImpairmentError("; ".join(errors))

    def close(self) -> list[str]:
        """Refuse further fires, restore everything still held, return the errors.

        An interrupt during one restore doesn't abandon the rest: every held
        entry is attempted, then the first interrupt is re-raised.
        """
        errors: list[str] = []
        interrupt: Optional[BaseException] = None
        with self._lock:
            self._closed = True
            for name in list(self._held):
                self._mark_cut_short(self._held[name])
                try:
                    err = self._restore(name)
                except BaseException as exc:  # noqa: BLE001 - re-raised below
                    interrupt = interrupt or exc
                    continue
                if err:
                    errors.append(err)
        for e in errors:
            logger.error("impairment_restore_failed", extra={"detail": e})
        if interrupt is not None:
            raise interrupt
        return errors
