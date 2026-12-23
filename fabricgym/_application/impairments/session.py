"""One run's impairments: preflight, validation, the driver thread, and teardown."""

from __future__ import annotations

import json
import logging
import signal
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable, Optional, Sequence

from fabricgym._application.impairments.clock import Clock, SystemClock
from fabricgym._application.impairments.events import RunEventStream
from fabricgym._application.impairments.ledger import (
    Ledger,
    LedgerEntry,
    Owner,
    OwnerState,
    owner_state,
)
from fabricgym._application.impairments.manager import ImpairmentError, ImpairmentManager
from fabricgym._application.impairments.scheduler import Scheduler
from fabricgym._application.impairments.spans import firing_spans
from fabricgym._application.impairments.validation import (
    ImpairmentValidationError,
    validate_impairments,
)
from fabricgym._domain.impairments.registry import ImpairmentContext, default_registry
from fabricgym._utils.atomic import atomic_write_text

if TYPE_CHECKING:
    from types import FrameType

    from fabricgym._application.impairments.events import RunEvent
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.fabric.deployed import DeployedTopology
    from fabricgym._domain.impairments.registry import ImpairmentRegistry
    from fabricgym._domain.impairments.spec import ImpairmentSpec
    from fabricgym._domain.otel import OtelRun

logger = logging.getLogger(__name__)

_DRIVER_JOIN_TIMEOUT_S = 30.0


class DanglingImpairments(RuntimeError):
    """The fabric's ledger holds entries from an earlier run; this run refuses.

    ``entries`` lists every dangling entry found, across every ledger read.

    Since: v1.0.0
    """

    def __init__(self, found: "list[tuple[Ledger, list[LedgerEntry], list[OwnerState]]]") -> None:
        self.entries = [e for _led, entries, _states in found for e in entries]
        """Every dangling ledger entry found, across every ledger read, in ledger
        order; each carries the kind, its restore spec and the owning run."""
        name = found[0][0].fabric_name
        blocks = []
        for led, entries, states in found:
            lines = "\n".join(
                f"  - {e.name} ({e.kind}), run {e.owner.run_id} on {e.owner.host} "
                f"pid {e.owner.pid}: {s}"
                for e, s in zip(entries, states, strict=True)
            )
            blocks.append(f"in {led.path}:\n{lines}")
        super().__init__(
            f"fabric '{name}' has impairments left applied\n"
            + "\n".join(blocks)
            + f"\nRun: fabricgym impairments recover {name}\n"
            f"or pass --ignore-dangling-impairments to run on the impaired fabric anyway."
        )


def preflight(
    ledgers: "Ledger | Sequence[Ledger]",
    *,
    ignore: bool,
    state_of: Callable[[Owner], OwnerState] = owner_state,
) -> list[LedgerEntry]:
    """Refuse a fabric with dangling entries, or with ``ignore`` warn and return them.

    Reads every ledger given (callers pass the fabric's ledger in every
    configured hierarchy, ``fabric_ledgers()``), each file once.
    """
    seen: set[Path] = set()
    found: list[tuple[Ledger, list[LedgerEntry], list[OwnerState]]] = []
    for led in [ledgers] if isinstance(ledgers, Ledger) else ledgers:
        key = led.path.resolve()
        if key in seen:
            continue
        seen.add(key)
        entries = led.entries()
        if entries:
            found.append((led, entries, [state_of(e.owner) for e in entries]))
    if not found:
        return []
    if not ignore:
        raise DanglingImpairments(found)
    ignored = [e for _led, entries, _states in found for e in entries]
    logger.warning(
        "impairments_dangling_ignored",
        extra={
            "fabric": found[0][0].fabric_name,
            "entries": [e.name for e in ignored],
            "ledgers": [str(led.path) for led, _e, _s in found],
        },
    )
    return ignored


class ImpairmentHandle:
    """Fire a manual impairment from a callback trial."""

    def __init__(self, name: str, manager: ImpairmentManager) -> None:
        self.name = name
        self._mgr = manager

    def inject(self) -> None:
        self._mgr.fire(self.name)

    def restore(self) -> None:
        self._mgr.release(self.name)


def _one_run(
    handles: "Iterable[ImpairmentHandle]",
) -> tuple[Optional[ImpairmentManager], list[str]]:
    handles = list(handles)
    managers = {id(h._mgr): h._mgr for h in handles}
    if len(managers) > 1:
        raise ValueError("impairments fired or restored together must all come from the same run")
    names = [h.name for h in handles]
    if len(set(names)) != len(names):
        raise ValueError(f"an impairment is listed twice: {names}")
    return (next(iter(managers.values())) if managers else None), names


def inject_together(handles: "Iterable[ImpairmentHandle]") -> None:
    """Inject several manual impairments at once, from a callback trial.

    ``inject()`` on each handle in turn would apply them one after another;
    this sends every device change out together, so a trial can take down
    several links (one impairment per switch) at the same moment. Each
    firing is recorded on its own, marked with the batch it belongs to.

    Args:
        handles: Handles from the trial's ``ctx.impairments``, e.g.
            ``[ctx.impairments[n] for n in names]``. Empty does nothing.

    Raises:
        ImpairmentError: One or more impairments could not be injected. A
            failed inject is restored; the others stay applied until
            [`restore_together`][] or the run's end. If a check before any
            device change fails (one is already applied, or its prior state
            could not be read), nothing is injected. The message names every
            impairment that failed.
        ValueError: The handles come from different runs, or one is listed
            twice.

    Since: v1.0.0
    """
    manager, names = _one_run(handles)
    if manager is not None:
        manager.fire_many(names)


def restore_together(handles: "Iterable[ImpairmentHandle]") -> None:
    """Restore several manual impairments at once, from a callback trial.

    Every restore and its check run together; one that is not applied is
    skipped, like ``restore()`` on its handle.

    Args:
        handles: Handles from the trial's ``ctx.impairments``. Empty does
            nothing.

    Raises:
        ImpairmentError: One or more restores failed, after every restore
            has been tried. A failed one stays on record for
            ``fabricgym impairments recover``; the message names each.
        ValueError: The handles come from different runs, or one is listed
            twice.

    Since: v1.0.0
    """
    manager, names = _one_run(handles)
    if manager is not None:
        manager.release_many(names)


class _SigTerm(SystemExit):
    """SIGTERM as an exception, so the run's teardown (and ``close()``) runs."""


class ImpairmentSession:
    """Owns one run's impairments from preflight to ``impairments.json``.

    The run's owner calls ``preflight()`` and ``validate()`` before anything
    deploys or runs, ``check_targets()`` once the deployed topology exists,
    ``open()`` just before the workload, and ``close()`` on every exit path.
    """

    def __init__(
        self,
        specs: "list[ImpairmentSpec]",
        *,
        topology: "Optional[DeployedTopology]",
        ledger: Optional[Ledger],
        run_id: str,
        registry: "ImpairmentRegistry" = default_registry,
        event_fidelity: dict[str, float],
        callback_run: bool,
        credential_store: "Optional[CredentialStore]" = None,
        ignore_dangling: bool = False,
        clock: Optional[Clock] = None,
        workload_name: Optional[str] = None,
        otel: "Optional[OtelRun]" = None,
        preflight_ledgers: "Sequence[Ledger]" = (),
    ) -> None:
        self._specs = list(specs)
        self._topology = topology
        self._ledger = ledger
        # Read, never written, by preflight(): the fabric's ledger in every
        # configured hierarchy, so a run on either surface sees the other's.
        # ``ledger`` is None only for a run that resolved no lab; such a
        # session has nothing to fire and is never opened.
        self._preflight_ledgers = [*([ledger] if ledger is not None else []), *preflight_ledgers]
        self._run_id = run_id
        self._registry = registry
        self._fidelity = event_fidelity
        self._callback_run = callback_run
        self._creds = credential_store
        self._ignore = ignore_dangling
        self._clock: Clock = clock if clock is not None else SystemClock()
        self._workload_name = workload_name
        self._otel = otel
        self.events = RunEventStream(self._clock)
        # Callers (CallbackRunner) keep a reference to this dict: never reassign it.
        self.handles: dict[str, ImpairmentHandle] = {}
        self.ignored_dangling: list[LedgerEntry] = []
        self._manager: Optional[ImpairmentManager] = None
        self._scheduler: Optional[Scheduler] = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._errors_lock = threading.Lock()
        self._errors: list[str] = []
        self._warnings: list[str] = []
        self._facts: dict[str, Any] = {}
        self._prev_sigterm: Any = None
        self._installed_sigterm = False
        self._term_during_close = False
        self._run_dir: Optional[Path] = None
        self._closed = False
        self._cancel_lock = threading.Lock()
        self._cancel_hooks: list[Callable[[str], None]] = []
        self._cancelled: Optional[str] = None

    @property
    def active(self) -> bool:
        """Whether this run has anything to record: declarations, or ignored dangling entries.

        Valid after ``preflight()``. An inactive session is not opened or
        closed, so a run with no impairments writes nothing and is unchanged.
        """
        return bool(self._specs) or bool(self.ignored_dangling)

    def add_cancel_hook(self, hook: "Callable[[str], None]") -> None:
        """Ask to be told, once, when a firing fails, so the workload can stop early.

        A failed fire fails the run at ``close()`` (docs/site/contributing/design/impairments.md#failures), so
        anything the workload does after it is wasted. The workload runner
        registers ``hook`` through ``RuntimeContext.on_cancel``; the first
        failed fire of a triggered impairment calls every hook with that
        failure's message, and a hook added after it is called at once. A
        manual impairment's failure raises into the trial that fired it, so
        it cancels nothing. A hook runs on the impairments'
        thread while an action lock is held: it must only signal the workload
        (set an event, send a signal) and return. An exception from it is
        logged. The workload then raises, and the run fails with the
        impairment's error, not the workload's (``RunOrchestrator``).
        """
        with self._cancel_lock:
            self._cancel_hooks.append(hook)
            reason = self._cancelled
        if reason is not None:
            self._call_cancel_hook(hook, reason)

    @property
    def workload_cancelled(self) -> Optional[str]:
        """The failure that cancelled the workload through its hooks; None if none did."""
        with self._cancel_lock:
            return self._cancelled

    def _cancel_workload(self, name: str, reason: str) -> None:
        if next(s for s in self._specs if s.name == name).trigger is None:
            return
        with self._cancel_lock:
            if self._cancelled is not None:
                return
            self._cancelled = reason
            hooks = list(self._cancel_hooks)
        logger.warning("impairment_cancelling_workload", extra={"reason": reason})
        for hook in hooks:
            self._call_cancel_hook(hook, reason)

    @staticmethod
    def _call_cancel_hook(hook: "Callable[[str], None]", reason: str) -> None:
        try:
            hook(reason)
        except Exception:  # noqa: BLE001 - the run fails at close() regardless
            logger.exception("impairment_cancel_hook_failed")

    def set_run_dir(self, path: Optional[Path]) -> None:
        self._run_dir = path

    def preflight(self) -> None:
        """Refuse a fabric with dangling ledger entries, whatever this run declares."""
        self.ignored_dangling = preflight(self._preflight_ledgers, ignore=self._ignore)

    def validate(self) -> None:
        if self._specs:
            self._registry.discover_plugins()
        validate_impairments(
            self._specs,
            topology=self._topology,
            registry=self._registry,
            event_fidelity=self._fidelity,
            callback_run=self._callback_run,
            workload_name=self._workload_name,
        )

    def _context(self) -> ImpairmentContext:
        return ImpairmentContext(
            topology=self._topology,  # type: ignore[arg-type]  # None only in unit tests
            credential_store=self._creds,
            run_id=self._run_id,
            warn=self._warn,
            facts=self._facts,
        )

    def _warn(self, message: str) -> None:
        logger.warning("impairment_warning", extra={"detail": message})
        with self._errors_lock:
            self._warnings.append(message)

    def check_targets(self) -> None:
        """Read-only live checks; refuse the run before anything changes."""
        errors: list[str] = []
        ctx = self._context()
        for spec in self._specs:
            check = self._registry.get(spec.kind).preflight
            if check is None:
                continue
            try:
                found = check(spec, ctx)
            except Exception as exc:  # one broken check must not hide the others
                found = [f"preflight check raised {type(exc).__name__}: {exc}"]
            errors.extend(f"impairment '{spec.name}': {e}" for e in found)
        if errors:
            raise ImpairmentValidationError(errors)

    # --- running ---

    def open(self) -> None:
        """Build adapters, start the driver thread, and make SIGTERM raise."""
        if self._ledger is None:
            raise ImpairmentError("internal: an opened impairment session needs a ledger")
        defs = {s.name: self._registry.get(s.kind) for s in self._specs}
        ctx = self._context()
        adapters = {s.name: defs[s.name].adapter_factory(s, ctx) for s in self._specs}
        manager = ImpairmentManager(
            self._specs,
            defs,
            adapters,
            self._ledger,
            Owner.current(self._run_id),
            self._clock,
            on_fire_failed=self._cancel_workload,
        )
        scheduler = Scheduler(self._specs, manager)
        self._manager, self._scheduler = manager, scheduler
        self.handles.update(
            {s.name: ImpairmentHandle(s.name, manager) for s in self._specs if s.trigger is None}
        )
        self.events.subscribe(self._on_event)
        self._thread = threading.Thread(target=self._drive, name="impairments", daemon=True)
        self._thread.start()
        self._install_sigterm()

    def _install_sigterm(self) -> None:
        """Only a run with impairments to restore takes SIGTERM over (docs/site/contributing/design/impairments.md#lifecycle)."""
        if not self._specs:
            return
        if threading.current_thread() is not threading.main_thread():
            logger.debug("impairments_sigterm_handler_skipped_not_main_thread")
            return
        self._prev_sigterm = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, self._raise_on_term)
        self._installed_sigterm = True

    @staticmethod
    def _raise_on_term(signum: int, frame: "Optional[FrameType]") -> None:
        raise _SigTerm(128 + signum)

    def _defer_term(self, signum: int, frame: "Optional[FrameType]") -> None:
        # A SIGTERM while close() restores must not abandon the restores half-way.
        self._term_during_close = True

    def _remember(self, exc: BaseException) -> None:
        with self._errors_lock:
            self._errors.append(str(exc))
        if not isinstance(exc, ImpairmentError):
            logger.exception("impairment_driver_unexpected_error", exc_info=exc)

    def _on_event(self, event: "RunEvent") -> None:
        """Schedule, then act on anything due now.

        Progress and every other event tick non-blocking: if the driver thread
        is mid-action this skips, and the driver picks the due entry up as soon
        as it is free, so a workload's progress-publishing thread never waits
        on an adapter. ``trial_end`` is the exception: it ticks blocking, so
        the trial's releases complete before the publisher returns. Otherwise
        an inject in flight on the driver (another impairment's) would make
        the release skip, and the next trial would start with this trial's
        impairment still applied. The publisher (CallbackRunner) has already
        captured the trial's elapsed time and window end by then, so waiting
        costs no measurement accuracy.

        Lock order: the publisher holds none of the scheduler's or manager's
        locks when it calls in, and the tick path always takes the scheduler's
        tick lock before the manager's action lock (the manager never calls
        back into the scheduler), so the blocking wait can't deadlock.
        """
        assert self._scheduler is not None
        if self._closed:  # a late event must not fire anything; fire() refuses too
            return
        try:
            self._scheduler.on_event(event)
            self._scheduler.tick(self._clock.now_ns(), blocking=event.kind == "trial_end")
        except Exception as exc:  # the workload never sees it; close() fails the run
            self._remember(exc)
        finally:
            self._wake.set()

    def _drive(self) -> None:
        assert self._scheduler is not None
        while not self._stop.is_set():
            self._wake.clear()  # before reading the queue, so no wake-up is lost
            due = self._scheduler.next_due_ns()
            now = self._clock.now_ns()
            if due is not None and due <= now:
                try:
                    self._scheduler.tick(now)
                except Exception as exc:  # keep ticking the others; close() fails the run
                    self._remember(exc)
                continue
            self._wake.wait(timeout=None if due is None else (due - now) / 1e9)

    def close(self, *, raise_errors: bool) -> None:
        """Restore everything held, emit the firings as spans, write ``impairments.json``.

        A second call is a no-op. With ``raise_errors`` the driver's, the
        restores' and the span emission's errors are raised
        together as one ``ImpairmentError``; without it (a run already failing)
        they are logged, so the workload's failure stays the run's outcome.
        """
        if self._closed:
            return
        self._closed = True
        on_main = threading.current_thread() is threading.main_thread()
        if self._installed_sigterm and on_main:
            signal.signal(signal.SIGTERM, self._defer_term)
        try:
            self._stop.set()
            self._wake.set()
            if self._thread is not None:
                self._thread.join(timeout=_DRIVER_JOIN_TIMEOUT_S)
                if self._thread.is_alive():
                    logger.warning("impairment_driver_still_running_at_close")
            if self._scheduler is not None:
                self._scheduler.finish()
            if self._manager is not None:
                restore_errors = self._manager.close()
                with self._errors_lock:
                    self._errors.extend(restore_errors)
                self._audit()
                self._emit_spans()
        finally:
            try:
                self._write_record()
            finally:
                self._restore_sigterm()
        with self._errors_lock:
            errors = list(self._errors)
        if errors and raise_errors and not self._term_during_close:
            raise ImpairmentError("; ".join(errors))
        for e in errors:
            logger.error("impairment_close_error", extra={"detail": e})
        if self._term_during_close:  # the signal deferred above, now that restores are done
            raise _SigTerm(128 + signal.SIGTERM)

    def _audit(self) -> None:
        """Each fired record against the run's telemetry, after one sync (docs/site/contributing/design/impairments.md#records)."""
        assert self._manager is not None
        if self._otel is None:
            return
        checks = [
            (r, check)
            for r in self._manager.records()
            if r.fired
            and r.inject
            and r.restore
            and (check := getattr(self._manager.adapter(r.name), "audit", None)) is not None
        ]
        if not checks:
            return
        try:
            self._otel.sync()
        except Exception as exc:  # the collector's health is judged at otel.stop()
            self._warn(f"impairment audit skipped: the run's collector did not sync ({exc})")
            return
        for rec, check in checks:
            try:
                # Round-tripped here so a plugin's non-JSON value (a numpy scalar)
                # can't fail _write_record and cost the run its impairments.json.
                rec.audit = json.loads(json.dumps(check(rec.to_dict(), self._otel)))
            except Exception as exc:  # noqa: BLE001 - an audit never fails the run
                rec.audit = {"status": "error", "error": str(exc)}
                self._warn(f"impairment {rec.name}: the telemetry audit failed ({exc})")

    def _emit_spans(self) -> None:
        """Send every record to the run's collector, once, while it is still up.

        ``close()`` runs before the orchestrator stops or aborts the collector.
        No records, no request. A span that cannot be emitted is a FabricGym
        component failing, so it fails the run like a failed restore does.
        """
        assert self._manager is not None
        records = self._manager.records()
        if self._otel is None or not records:
            return
        specs = {s.name: s for s in self._specs}
        try:
            self._otel.emit_spans(firing_spans(records, specs, close_ns=self._clock.now_ns()))
        except Exception as exc:  # transport or collector refusal: fail the run, not the restores
            with self._errors_lock:
                self._errors.append(f"impairment spans could not be emitted: {exc}")

    def _restore_sigterm(self) -> None:
        if not self._installed_sigterm:
            return
        if threading.current_thread() is not threading.main_thread():
            # signal.signal() only works on the main thread; the handler stays.
            logger.warning("impairments_sigterm_handler_not_restored_off_main_thread")
            return
        signal.signal(signal.SIGTERM, self._prev_sigterm)
        self._installed_sigterm = False

    def _write_record(self) -> None:
        if self._run_dir is None or self._manager is None:
            return
        doc = {
            "declarations": [s.model_dump(mode="json") for s in self._specs],
            "firings": self.records(),
            "cycles": self._scheduler.cycles() if self._scheduler else {},
            "warnings": self.warning_lines(),
        }
        atomic_write_text(self._run_dir / "impairments.json", json.dumps(doc, indent=2) + "\n")

    # --- what the run records ---

    def records(self) -> list[dict[str, Any]]:
        return [r.to_dict() for r in self._manager.records()] if self._manager else []

    def warning_lines(self) -> list[str]:
        """The manager's warning lines plus one per ignored dangling entry."""
        lines = self._manager.warning_lines() if self._manager else []
        lines += [
            f"ran with impairment {e.name} left applied by run {e.owner.run_id} "
            f"(--ignore-dangling-impairments)"
            for e in self.ignored_dangling
        ]
        with self._errors_lock:
            lines += self._warnings
        return lines

    def summary(self) -> dict[str, Any]:
        """The manifest's ``impairments`` block."""
        recs = self._manager.records() if self._manager else []
        return {
            "file": "impairments.json",
            "declared": len(self._specs),
            "fired": sum(1 for r in recs if r.fired),
            "warnings": len(self.warning_lines()),
            "ignored_dangling": [e.to_dict() for e in self.ignored_dangling],
        }
