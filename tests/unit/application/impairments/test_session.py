import json
import logging
import signal
import threading
import time
from typing import Callable

import pytest

from fabricgym._application.impairments.ledger import Ledger, LedgerEntry, Owner
from fabricgym._application.impairments.manager import ImpairmentError
from fabricgym._application.impairments.session import (
    DanglingImpairments,
    ImpairmentSession,
    preflight,
)
from fabricgym._application.impairments.validation import ImpairmentValidationError
from fabricgym._domain.impairments.registry import ImpairmentRegistry
from fabricgym._domain.impairments.spec import ImpairmentSpec
from tests.impairment_fakes import FakeImpairment, fake_definition

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _restore_sigterm():
    """A test that fails before close() must not leave its handler for the next."""
    before = signal.getsignal(signal.SIGTERM)
    yield
    signal.signal(signal.SIGTERM, before)


def _reg(store):
    r = ImpairmentRegistry()
    r.register(fake_definition(adapters=store))
    return r


def _ledger(tmp_path):
    return Ledger(tmp_path / "fabric", "f")


def _session(tmp_path, specs, store, **kw):
    return ImpairmentSession(
        specs,
        topology=None,
        ledger=_ledger(tmp_path),
        run_id="r",
        registry=_reg(store),
        event_fidelity={},
        callback_run=True,
        **kw,
    )


def _opened(tmp_path, specs, store, **kw):
    s = _session(tmp_path, specs, store, **kw)
    s.preflight()
    s.validate()
    s.open()
    return s


def _until(pred: Callable[[], bool], timeout: float = 5.0) -> bool:
    """Bounded wait for a condition another thread makes true."""
    deadline = time.monotonic() + timeout
    tick = threading.Event()
    while not pred():
        if time.monotonic() > deadline:
            return False
        tick.wait(0.005)
    return True


def _timed(name, *, offset=0.0, hold=None, anchor="run_start", tolerance=0.5):
    trigger = {"anchor": {"kind": anchor}, "offset": offset, "tolerance": tolerance}
    if hold is not None:
        trigger["hold"] = hold
    return ImpairmentSpec(name=name, kind="fake", target={"id": name}, trigger=trigger)


def _manual(name):
    return ImpairmentSpec(name=name, kind="fake", target={"id": name})


class BlockingInject(FakeImpairment):
    """inject() blocks until ``go`` is set; ``started`` says it is in flight."""

    def __init__(self, target):
        super().__init__(target)
        self.started = threading.Event()
        self.go = threading.Event()

    def inject(self):
        self.started.set()
        assert self.go.wait(5)
        return super().inject()


# --- preflight ---


def test_preflight_blocks_and_ignore_returns(tmp_path):
    led = _ledger(tmp_path)
    led.add(LedgerEntry("a", "tests.fake", {"target": {}}, 1, Owner.current("old")))
    with pytest.raises(DanglingImpairments, match="fabricgym impairments recover f") as exc:
        preflight(led, ignore=False, state_of=lambda _o: "dead")
    assert [e.name for e in exc.value.entries] == ["a"]
    assert "dead" in str(exc.value)
    assert [e.name for e in preflight(led, ignore=True, state_of=lambda _o: "dead")] == ["a"]


def test_preflight_reads_every_ledger_once_and_names_each_file(tmp_path):
    from fabricgym._application.impairments.ledger import Ledger

    lab, lib = Ledger(tmp_path / "lab", "f"), Ledger(tmp_path / "lib", "f")
    lab.add(LedgerEntry("a", "tests.fake", {"target": {}}, 1, Owner.current("old")))
    lib.add(LedgerEntry("b", "tests.fake", {"target": {}}, 1, Owner.current("old")))
    same_as_lab = Ledger(tmp_path / "lab", "f")
    with pytest.raises(DanglingImpairments) as exc:
        preflight([lab, lib, same_as_lab], ignore=False, state_of=lambda _o: "dead")
    assert [e.name for e in exc.value.entries] == ["a", "b"]
    assert str(lab.path) in str(exc.value) and str(lib.path) in str(exc.value)
    ignored = preflight([lab, same_as_lab, lib], ignore=True, state_of=lambda _o: "dead")
    assert [e.name for e in ignored] == ["a", "b"]


def test_preflight_empty_ledger(tmp_path):
    assert preflight(_ledger(tmp_path), ignore=False) == []


def test_preflight_runs_with_zero_specs(tmp_path):
    led = _ledger(tmp_path)
    led.add(LedgerEntry("a", "tests.fake", {"target": {}}, 1, Owner.current("old")))
    s = _session(tmp_path, [], {})
    with pytest.raises(DanglingImpairments):
        s.preflight()


def test_ignored_dangling_reaches_summary_and_warnings(tmp_path):
    led = _ledger(tmp_path)
    led.add(LedgerEntry("old", "tests.fake", {"target": {}}, 1, Owner.current("prev-run")))
    s = _session(tmp_path, [], {}, ignore_dangling=True)
    s.preflight()
    assert [e.name for e in s.ignored_dangling] == ["old"]
    assert s.summary()["ignored_dangling"][0]["name"] == "old"
    assert s.warning_lines() == [
        "ran with impairment old left applied by run prev-run (--ignore-dangling-impairments)"
    ]
    # The manifest's count matches the lines it adds to warnings (final review Minor 5).
    assert s.summary()["warnings"] == len(s.warning_lines()) == 1


# --- validation and target checks ---


def test_check_targets_collects_adapter_preflight_errors(tmp_path):
    reg = ImpairmentRegistry()
    reg.register(fake_definition(adapters={}, preflight_errors=["host h1: no systemd-run"]))
    s = ImpairmentSession(
        [_manual("a"), _manual("b")],
        topology=None,
        ledger=_ledger(tmp_path),
        run_id="r",
        registry=reg,
        event_fidelity={},
        callback_run=True,
    )
    s.preflight()
    s.validate()
    with pytest.raises(ImpairmentValidationError) as exc:
        s.check_targets()
    assert exc.value.errors == [
        "impairment 'a': host h1: no systemd-run",
        "impairment 'b': host h1: no systemd-run",
    ]


def test_validate_rejects_manual_on_non_callback_run(tmp_path):
    s = _session(tmp_path, [_manual("m")], {})
    s._callback_run = False
    with pytest.raises(ImpairmentValidationError, match="only a callback run"):
        s.validate()


# --- timed triggers ---


def test_timed_trigger_fires_in_real_time(tmp_path):
    store: dict[str, FakeImpairment] = {}
    s = _opened(tmp_path, [_timed("a", offset=0.05, hold=0.05)], store)
    s.events.publish_lifecycle("run_start")
    assert _until(lambda: "a" in store and store["a"].calls == ["inject", "restore", "verify"])
    s.close(raise_errors=True)
    assert store["a"].calls == ["inject", "restore", "verify"]
    assert s.summary()["fired"] == 1


def test_offset_zero_fires_inline_before_publish_returns(tmp_path):
    store: dict[str, FakeImpairment] = {}
    s = _opened(tmp_path, [_timed("a", anchor="trial_start")], store)
    s.events.publish_lifecycle("trial_start", trial=0)
    assert store["a"].impaired  # no wait: the publishing thread fired it
    s.events.publish_lifecycle("trial_end", trial=0)
    assert not store["a"].impaired  # released at its trial_end, inline too
    s.close(raise_errors=True)
    assert store["a"].calls == ["inject", "restore", "verify"]


def test_publish_returns_promptly_while_driver_inject_blocks(tmp_path):
    store: dict[str, FakeImpairment] = {"slow": BlockingInject({"id": "slow"})}
    slow = store["slow"]
    assert isinstance(slow, BlockingInject)
    s = _opened(
        tmp_path,
        [_timed("slow", offset=0.02, hold=10.0), _timed("fast", anchor="trial_start")],
        store,
    )
    s.events.publish_lifecycle("run_start")
    assert slow.started.wait(5)  # the driver is now inside a blocking inject
    published = threading.Event()

    def publish():
        s.events.publish_lifecycle("trial_start", trial=0)
        published.set()

    threading.Thread(target=publish, daemon=True).start()
    try:
        assert published.wait(2), "publishing blocked behind the driver's in-flight inject"
        assert not store["fast"].impaired  # skipped inline; left to the driver
    finally:
        slow.go.set()
    assert _until(lambda: store["fast"].impaired)  # the driver fired it after the slow one
    s.close(raise_errors=True)
    assert store["fast"].calls == ["inject", "restore", "verify"]
    assert slow.calls == ["inject", "restore", "verify"]


def test_driver_inject_failure_surfaces_at_close(tmp_path):
    store = {"a": FakeImpairment({"id": "a"}, fail_inject=True)}
    s = _opened(tmp_path, [_timed("a", offset=0.02, hold=0.05)], store)
    s.events.publish_lifecycle("run_start")
    assert _until(lambda: store["a"].calls == ["inject!", "restore", "verify"])
    with pytest.raises(ImpairmentError, match="inject failed"):
        s.close(raise_errors=True)


def test_driver_keeps_ticking_after_a_failure(tmp_path):
    store = {"bad": FakeImpairment({"id": "bad"}, fail_inject=True)}
    s = _opened(
        tmp_path,
        [_timed("bad", offset=0.02, hold=0.05), _timed("good", offset=0.1, hold=0.02)],
        store,
    )
    s.events.publish_lifecycle("run_start")
    assert _until(
        lambda: "good" in store and store["good"].calls == ["inject", "restore", "verify"]
    )
    with pytest.raises(ImpairmentError, match="'bad' inject failed"):
        s.close(raise_errors=True)
    assert s.summary()["fired"] == 1


def test_inline_inject_failure_surfaces_at_close_not_in_publish(tmp_path):
    store = {"a": FakeImpairment({"id": "a"}, fail_inject=True)}
    s = _opened(tmp_path, [_timed("a")], store)
    s.events.publish_lifecycle("run_start")  # must not raise into the workload
    assert store["a"].calls == ["inject!", "restore", "verify"]
    with pytest.raises(ImpairmentError, match="inject failed"):
        s.close(raise_errors=True)


def test_unmatched_trigger_is_recorded_not_fired(tmp_path):
    s = _opened(tmp_path, [_timed("a", anchor="trial_start")], {})
    s.close(raise_errors=True)
    assert s.summary() == {
        "file": "impairments.json",
        "declared": 1,
        "fired": 0,
        "warnings": 1,
        "ignored_dangling": [],
    }
    assert s.warning_lines() == ["impairment a never fired: its anchor did not arrive"]


# --- manual handles ---


def test_manual_handle(tmp_path):
    store: dict[str, FakeImpairment] = {}
    s = _opened(tmp_path, [_manual("m")], store)
    s.handles["m"].inject()
    assert store["m"].impaired
    s.handles["m"].restore()
    s.close(raise_errors=True)
    assert store["m"].calls == ["inject", "restore", "verify"]


def test_open_updates_handles_in_place(tmp_path):
    s = _session(tmp_path, [_manual("m"), _timed("t")], {})
    live = s.handles
    s.preflight()
    s.validate()
    s.open()
    assert s.handles is live
    assert list(live) == ["m"]  # manual specs only
    s.close(raise_errors=True)


# --- close ---


def test_close_restores_held_on_failure_path(tmp_path):
    store: dict[str, FakeImpairment] = {}
    s = _session(tmp_path, [_manual("m")], store)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    s.set_run_dir(run_dir)
    s.preflight()
    s.validate()
    s.open()
    s.handles["m"].inject()
    s.close(raise_errors=False)
    assert store["m"].calls[-2:] == ["restore", "verify"]
    written = json.loads((run_dir / "impairments.json").read_text())
    assert written["declarations"] == [_manual("m").model_dump(mode="json")]
    assert written["firings"][0]["name"] == "m"
    assert written["firings"][0]["restore"] is not None
    assert not _ledger(tmp_path).entries()


def test_close_restore_failure_keeps_ledger_writes_json_then_raises(tmp_path):
    store = {"m": FakeImpairment({"id": "m"}, fail_restore=True)}
    s = _session(tmp_path, [_manual("m")], store)
    s.set_run_dir(tmp_path)
    s.preflight()
    s.validate()
    s.open()
    s.handles["m"].inject()
    with pytest.raises(ImpairmentError, match="impairments recover f"):
        s.close(raise_errors=True)
    assert [e.name for e in _ledger(tmp_path).entries()] == ["m"]
    written = json.loads((tmp_path / "impairments.json").read_text())
    assert "restore" in written["firings"][0]["error"]


def test_close_without_raise_logs_errors(tmp_path, caplog):
    store = {"m": FakeImpairment({"id": "m"}, fail_restore=True)}
    s = _opened(tmp_path, [_manual("m")], store)
    s.handles["m"].inject()
    with caplog.at_level(logging.ERROR):
        s.close(raise_errors=False)
    assert any(r.getMessage() == "impairment_close_error" for r in caplog.records)


def test_close_is_idempotent(tmp_path):
    store = {"m": FakeImpairment({"id": "m"}, fail_restore=True)}
    s = _opened(tmp_path, [_manual("m")], store)
    s.handles["m"].inject()
    with pytest.raises(ImpairmentError):
        s.close(raise_errors=True)
    calls = list(store["m"].calls)
    s.close(raise_errors=False)  # the failure path's second close is a no-op
    s.close(raise_errors=True)
    assert store["m"].calls == calls


def test_close_on_keyboard_interrupt_restores_and_writes_json(tmp_path):
    store: dict[str, FakeImpairment] = {}
    s = _session(tmp_path, [_manual("m")], store)
    s.set_run_dir(tmp_path)
    s.preflight()
    s.validate()
    with pytest.raises(KeyboardInterrupt):
        s.open()
        try:
            s.handles["m"].inject()
            raise KeyboardInterrupt
        except BaseException:
            s.close(raise_errors=False)
            raise
    assert store["m"].calls == ["inject", "restore", "verify"]
    assert json.loads((tmp_path / "impairments.json").read_text())["firings"][0]["name"] == "m"


def test_close_writes_json_even_if_interrupted_inside_close(tmp_path):
    class InterruptedRestore(FakeImpairment):
        def restore(self):
            raise KeyboardInterrupt

    store: dict[str, FakeImpairment] = {"m": InterruptedRestore({"id": "m"})}
    s = _session(tmp_path, [_manual("m")], store)
    s.set_run_dir(tmp_path)
    s.preflight()
    s.validate()
    s.open()
    s.handles["m"].inject()
    with pytest.raises(KeyboardInterrupt):
        s.close(raise_errors=False)
    assert (tmp_path / "impairments.json").is_file()


# --- SIGTERM ---


def test_sigterm_handler_installed_and_restored(tmp_path):
    before = signal.getsignal(signal.SIGTERM)
    s = _opened(tmp_path, [_manual("m")], {})
    assert signal.getsignal(signal.SIGTERM) is not before
    s.close(raise_errors=True)
    assert signal.getsignal(signal.SIGTERM) is before


def test_sigterm_raises_and_close_restores(tmp_path):
    store: dict[str, FakeImpairment] = {}
    s = _opened(tmp_path, [_manual("m")], store)
    with pytest.raises(SystemExit) as exc:
        try:
            s.handles["m"].inject()
            signal.raise_signal(signal.SIGTERM)
        except BaseException:
            s.close(raise_errors=False)
            raise
    assert exc.value.code == 128 + signal.SIGTERM
    assert store["m"].calls == ["inject", "restore", "verify"]


def test_sigterm_during_close_is_deferred_until_restores_finish(tmp_path):
    class TermOnRestore(FakeImpairment):
        def restore(self):
            signal.raise_signal(signal.SIGTERM)
            return super().restore()

    store: dict[str, FakeImpairment] = {
        "a": TermOnRestore({"id": "a"}),
        "b": FakeImpairment({"id": "b"}),
    }
    before = signal.getsignal(signal.SIGTERM)
    s = _session(tmp_path, [_manual("a"), _manual("b")], store)
    s.set_run_dir(tmp_path)
    s.preflight()
    s.validate()
    s.open()
    s.handles["a"].inject()
    s.handles["b"].inject()
    with pytest.raises(SystemExit):
        s.close(raise_errors=False)
    assert store["a"].calls == ["inject", "restore", "verify"]
    assert store["b"].calls == ["inject", "restore", "verify"]
    assert (tmp_path / "impairments.json").is_file()
    assert signal.getsignal(signal.SIGTERM) is before


def test_open_in_worker_thread_skips_signal(tmp_path, caplog):
    errors: list[BaseException] = []
    before = signal.getsignal(signal.SIGTERM)

    def work():
        try:
            s = _opened(tmp_path, [_manual("m")], {})
            s.close(raise_errors=True)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    with caplog.at_level(logging.DEBUG, logger="fabricgym._application.impairments.session"):
        t = threading.Thread(target=work)
        t.start()
        t.join(10)
    assert not t.is_alive()
    assert errors == []
    assert signal.getsignal(signal.SIGTERM) is before
    assert any(
        r.getMessage() == "impairments_sigterm_handler_skipped_not_main_thread"
        for r in caplog.records
    )


# --- fix round 1 (task 7 review) ---


def test_zero_spec_open_leaves_sigterm_unchanged(tmp_path):
    before = signal.getsignal(signal.SIGTERM)
    s = _opened(tmp_path, [], {})
    assert signal.getsignal(signal.SIGTERM) is before
    s.close(raise_errors=True)
    assert signal.getsignal(signal.SIGTERM) is before


def test_close_from_worker_thread_still_restores(tmp_path, caplog):
    store: dict[str, FakeImpairment] = {}
    original = signal.getsignal(signal.SIGTERM)
    try:
        s = _opened(tmp_path, [_manual("m")], store)  # handler installed on the main thread
        s.set_run_dir(tmp_path)
        s.handles["m"].inject()
        errors: list[BaseException] = []

        def work():
            try:
                s.close(raise_errors=True)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        with caplog.at_level(logging.WARNING, logger="fabricgym._application.impairments.session"):
            t = threading.Thread(target=work)
            t.start()
            t.join(10)
        assert not t.is_alive()
        assert errors == []
        assert store["m"].calls == ["inject", "restore", "verify"]
        assert (tmp_path / "impairments.json").is_file()
        assert any(
            r.getMessage() == "impairments_sigterm_handler_not_restored_off_main_thread"
            for r in caplog.records
        )
    finally:
        # close() off the main thread cannot uninstall the handler; do it here
        # so the session's SIGTERM handler never outlives this test.
        signal.signal(signal.SIGTERM, original)


def test_trial_end_drops_a_waiting_fire_and_reads_never_wait_behind_an_inject(tmp_path):
    """The reviewer's probe, narrowed: trial_end drops a waiting fire and records it.

    The trial_end publish itself now waits for the driver's in-flight inject
    (its releases must land before the next trial starts), but the drop is
    recorded before it waits, and reading records, warnings and the summary
    never waits behind the inject.
    """
    store: dict[str, FakeImpairment] = {"slow": BlockingInject({"id": "slow"})}
    slow = store["slow"]
    assert isinstance(slow, BlockingInject)
    s = _opened(
        tmp_path,
        [
            _timed("slow", offset=0.02, hold=10.0),
            _timed("late", anchor="trial_start", offset=5.0),
        ],
        store,
    )
    s.events.publish_lifecycle("trial_start", trial=0)
    s.events.publish_lifecycle("run_start")
    assert slow.started.wait(5)
    published = threading.Event()
    read = threading.Event()
    seen: dict[str, object] = {}
    never_fired = "impairment late never fired: its trial or the run ended before it was due"

    def publish():
        s.events.publish_lifecycle("trial_end", trial=0)
        published.set()

    def read_all():
        seen["dropped"] = _until(lambda: never_fired in s.warning_lines())
        seen["records"] = s.records()
        seen["summary"] = s.summary()
        read.set()

    threading.Thread(target=publish, daemon=True).start()
    threading.Thread(target=read_all, daemon=True).start()
    try:
        assert read.wait(3), "a read blocked behind the in-flight inject"
        assert seen["dropped"] is True
        assert not published.is_set()  # trial_end waits for the in-flight inject
    finally:
        slow.go.set()
    assert published.wait(5)
    s.close(raise_errors=True)
    assert slow.calls == ["inject", "restore", "verify"]


def test_trial_end_release_completes_before_publish_returns_despite_inflight_inject(
    tmp_path,
):
    """Final review I3: a trial's no-hold release can't slip into the next trial.

    Another impairment's inject is in flight on the driver when trial_end
    arrives. A non-blocking tick would skip, leaving ``a`` applied while the
    next trial starts; the blocking trial_end tick releases it before the
    publisher returns.
    """
    store: dict[str, FakeImpairment] = {"slow": BlockingInject({"id": "slow"})}
    slow = store["slow"]
    assert isinstance(slow, BlockingInject)
    s = _opened(
        tmp_path,
        [_timed("slow", offset=0.02, hold=10.0), _timed("a", anchor="trial_start")],
        store,
    )
    s.events.publish_lifecycle("trial_start", trial=0)
    assert store["a"].impaired  # fired inline: the driver was idle
    s.events.publish_lifecycle("run_start")
    assert slow.started.wait(5)  # the driver is now inside slow's inject
    returned = threading.Event()
    seen: dict[str, object] = {}

    def publish():
        s.events.publish_lifecycle("trial_end", trial=0)
        seen["a_impaired_on_return"] = store["a"].impaired
        returned.set()

    threading.Thread(target=publish, daemon=True).start()
    try:
        assert not returned.wait(0.3), "trial_end returned while a's release was still queued"
        assert store["a"].impaired
    finally:
        slow.go.set()
    assert returned.wait(5)
    assert seen["a_impaired_on_return"] is False
    assert store["a"].calls == ["inject", "restore", "verify"]
    s.close(raise_errors=True)
    assert slow.calls == ["inject", "restore", "verify"]


def test_event_after_close_fires_nothing(tmp_path):
    store: dict[str, FakeImpairment] = {}
    s = _opened(tmp_path, [_timed("a", anchor="trial_start")], store)
    s.close(raise_errors=True)
    s.events.publish_lifecycle("trial_start", trial=0)
    assert store["a"].calls == []
    assert _ledger(tmp_path).entries() == []


def test_handle_inject_after_close_raises(tmp_path):
    store: dict[str, FakeImpairment] = {}
    s = _opened(tmp_path, [_manual("m")], store)
    handle = s.handles["m"]  # a CallbackRunner keeps these past the session
    s.close(raise_errors=True)
    with pytest.raises(ImpairmentError, match="closed"):
        handle.inject()
    assert store["m"].calls == []
    assert _ledger(tmp_path).entries() == []


def test_keyboard_interrupt_inside_inject_is_restored_at_close(tmp_path):
    class KbiInject(FakeImpairment):
        def inject(self):
            raise KeyboardInterrupt

    store: dict[str, FakeImpairment] = {"m": KbiInject({"id": "m"})}
    s = _opened(tmp_path, [_manual("m")], store)
    with pytest.raises(KeyboardInterrupt):
        try:
            s.handles["m"].inject()
        except BaseException:
            s.close(raise_errors=False)
            raise
    assert store["m"].calls == ["restore", "verify"]
    assert _ledger(tmp_path).entries() == []
    (rec,) = s.records()
    assert rec["fired"] is False and rec["error"] == "inject interrupted: KeyboardInterrupt"


def test_check_targets_collects_a_raising_preflight(tmp_path):
    reg = ImpairmentRegistry()
    defn = fake_definition(adapters={})
    calls: list[str] = []

    def check(spec, _ctx):
        calls.append(spec.name)
        if spec.name == "a":
            raise RuntimeError("host unreachable")
        return ["not ready"]

    defn.preflight = check
    reg.register(defn)
    s = ImpairmentSession(
        [_manual("a"), _manual("b")],
        topology=None,
        ledger=_ledger(tmp_path),
        run_id="r",
        registry=reg,
        event_fidelity={},
        callback_run=True,
    )
    with pytest.raises(ImpairmentValidationError) as exc:
        s.check_targets()
    assert calls == ["a", "b"]
    assert exc.value.errors == [
        "impairment 'a': preflight check raised RuntimeError: host unreachable",
        "impairment 'b': not ready",
    ]


def test_active_only_with_declarations_or_ignored_dangling(tmp_path):
    store: dict[str, FakeImpairment] = {}
    empty = _session(tmp_path, [], store)
    empty.preflight()
    assert not empty.active
    assert _session(tmp_path, [_manual("m")], store).active
    _ledger(tmp_path).add(
        LedgerEntry("old", "tests.fake", {"target": {"id": "old"}}, 1, Owner("other", 1, "x", "r0"))
    )
    ignoring = _session(tmp_path, [], store, ignore_dangling=True)
    ignoring.preflight()
    assert ignoring.active


# --- OTLP spans (spec C's emit_spans) ---


class FakeOtel:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[list] = []

    def emit_spans(self, spans):
        self.calls.append(list(spans))
        if self.fail:
            raise RuntimeError("collector refused")

    @property
    def spans(self) -> list:
        return [sp for call in self.calls for sp in call]


def _fired_manual(tmp_path, otel, **kw):
    s = _opened(tmp_path, [_manual("m")], {}, otel=otel, **kw)
    s.handles["m"].inject()
    s.handles["m"].restore()
    return s


def test_spans_emitted_once_at_close(tmp_path):
    otel = FakeOtel()
    s = _fired_manual(tmp_path, otel)
    assert otel.calls == []  # nothing until close
    s.close(raise_errors=True)
    s.close(raise_errors=True)  # idempotent: emitted once
    assert len(otel.calls) == 1
    assert [sp.name for sp in otel.spans] == ["impairment.m"]
    assert [e.name for e in otel.spans[0].events] == ["inject", "restore", "verify"]


def test_span_emission_failure_fails_a_good_run(tmp_path):
    s = _fired_manual(tmp_path, FakeOtel(fail=True))
    s.set_run_dir(tmp_path)
    with pytest.raises(
        ImpairmentError, match="impairment spans could not be emitted: collector refused"
    ):
        s.close(raise_errors=True)
    assert (tmp_path / "impairments.json").exists()  # the record is still written


def test_span_emission_failure_on_a_failing_run_is_logged(tmp_path, caplog):
    s = _fired_manual(tmp_path, FakeOtel(fail=True))
    with caplog.at_level(logging.ERROR):
        s.close(raise_errors=False)
    assert any("collector refused" in str(r.__dict__.get("detail")) for r in caplog.records)


def test_no_records_emits_nothing(tmp_path):
    """R13-EMPTY: an opened session that recorded nothing never calls the collector."""
    otel = FakeOtel(fail=True)
    s = _opened(tmp_path, [_manual("m")], {}, otel=otel)
    s.close(raise_errors=True)
    assert otel.calls == []


def test_never_opened_session_emits_nothing(tmp_path):
    otel = FakeOtel(fail=True)
    s = _session(tmp_path, [_manual("m")], {}, otel=otel)
    s.close(raise_errors=True)
    assert otel.calls == []


def test_unanchored_miss_is_a_span_at_close_time(tmp_path):
    """R13-EPOCH: a trigger whose anchor never arrived is placed at close time, not 0."""
    from tests.impairment_fakes import FakeClock

    clock = FakeClock()
    otel = FakeOtel()
    s = _opened(tmp_path, [_timed("a", anchor="trial_start")], {}, otel=otel, clock=clock)
    clock.advance(2.0)
    s.close(raise_errors=True)
    (span,) = otel.spans
    assert span.attributes["impairment.status"] == "not_fired"
    assert span.start_ns == span.end_ns == clock.now_ns()


def test_without_otel_close_is_unchanged(tmp_path):
    s = _fired_manual(tmp_path, None)
    s.close(raise_errors=True)
    assert s.records()[0]["fired"] is True


def test_firing_held_until_close_ends_at_the_close_time_restore(tmp_path):
    from tests.impairment_fakes import FakeClock

    clock = FakeClock()
    store: dict = {}
    otel = FakeOtel()
    s = _opened(tmp_path, [_manual("m")], store, otel=otel, clock=clock)
    store["m"].clock = clock  # the adapter stamps its actions from the same clock
    s.handles["m"].inject()
    injected_ns = clock.now_ns()
    clock.advance(3.0)
    s.close(raise_errors=True)  # restores and verifies the held firing, then emits
    (span,) = otel.spans
    rec = s.records()[0]
    assert span.start_ns == injected_ns
    assert span.end_ns == rec["verify"]["completed_ns"] == clock.now_ns()
    assert rec["restore"]["completed_ns"] == clock.now_ns()
    assert [e.name for e in span.events] == ["inject", "restore", "verify"]


def _periodic(name, *, hold, period, count=None, anchor="run_start"):
    trigger = {"anchor": {"kind": anchor}, "hold": hold, "period": period, "tolerance": 0.5}
    if count is not None:
        trigger["count"] = count
    return ImpairmentSpec(name=name, kind="fake", target={"id": name}, trigger=trigger)


def test_impairments_json_records_each_cycle(tmp_path):
    from tests.impairment_fakes import FakeClock

    clock = FakeClock()
    s = _opened(tmp_path, [_periodic("p", hold=2.0, period=10.0, count=1)], {}, clock=clock)
    s.set_run_dir(tmp_path)
    s.events.publish_lifecycle("run_start")
    clock.advance(3.0)
    s.close(raise_errors=True)
    doc = json.loads((tmp_path / "impairments.json").read_text())
    assert doc["cycles"] == {
        "p": {"firings": 1, "stopped": "count_reached", "anchor_ignored_while_cycling": False}
    }


def test_cycle_restore_failure_stops_it_and_fails_the_run_at_close(tmp_path):
    """Review focus 1: no second inject onto a target in an unknown state, and close() fails."""
    store = {"p": FakeImpairment({"id": "p"}, fail_restore=True)}
    s = _opened(tmp_path, [_periodic("p", hold=0.05, period=0.2)], store)
    s.events.publish_lifecycle("run_start")
    assert _until(lambda: "restore!" in store["p"].calls)
    threading.Event().wait(0.5)  # two more periods: a running cycle would have injected again
    assert store["p"].calls.count("inject") == 1
    with pytest.raises(ImpairmentError, match=r"'p' restore failed.*fabricgym impairments recover"):
        s.close(raise_errors=True)


def test_impairments_json_has_a_cycle_summary_for_an_anchor_that_never_arrived(tmp_path):
    from tests.impairment_fakes import FakeClock

    spec = _periodic("p", hold=2.0, period=10.0, anchor="trial_start")
    s = _opened(tmp_path, [spec], {}, clock=FakeClock())
    s.set_run_dir(tmp_path)
    s.events.publish_lifecycle("run_start")
    s.close(raise_errors=True)
    doc = json.loads((tmp_path / "impairments.json").read_text())
    assert doc["cycles"] == {
        "p": {"firings": 0, "stopped": "scope_ended", "anchor_ignored_while_cycling": False}
    }


class AuditOtel(FakeOtel):
    def __init__(self, *, sync_fails: bool = False):
        super().__init__()
        self.sync_fails = sync_fails
        self.syncs = 0

    def sync(self, timeout=None):
        self.syncs += 1
        if self.sync_fails:
            raise RuntimeError("sync timed out")

    def read(self, table):
        raise AssertionError("the fake adapter's audit does not read")


class AuditingFake(FakeImpairment):
    def audit(self, record, otel):
        return {
            "status": "ok",
            "window_ns": record["restore"]["started_ns"] - record["inject"]["completed_ns"],
        }


def test_audit_runs_once_per_fired_record_after_one_sync(tmp_path):
    store = {"m": AuditingFake({"id": "m"})}
    otel = AuditOtel()
    s = _opened(tmp_path, [_manual("m")], store, otel=otel)
    s.set_run_dir(tmp_path)
    s.handles["m"].inject()
    s.handles["m"].restore()
    s.close(raise_errors=True)
    assert otel.syncs == 1
    [rec] = s.records()
    assert rec["audit"]["status"] == "ok"
    assert (
        json.loads((tmp_path / "impairments.json").read_text())["firings"][0]["audit"]["status"]
        == "ok"
    )


def test_audit_sync_failure_skips_with_one_warning(tmp_path):
    store = {"m": AuditingFake({"id": "m"})}
    s = _opened(tmp_path, [_manual("m")], store, otel=AuditOtel(sync_fails=True))
    s.handles["m"].inject()
    s.handles["m"].restore()
    s.close(raise_errors=True)  # never fails the run
    assert s.records()[0]["audit"] is None
    assert sum("audit skipped" in w for w in s.warning_lines()) == 1


class RaisingAudit(FakeImpairment):
    def audit(self, record, otel):
        raise RuntimeError("gauge table unreadable")


class NonJsonAudit(FakeImpairment):
    def audit(self, record, otel):
        return {"status": "ok", "peak": object()}  # a plugin's numpy scalar, say


def _audited(tmp_path, adapter):
    s = _opened(tmp_path, [_manual("m")], {"m": adapter}, otel=AuditOtel())
    s.set_run_dir(tmp_path)
    s.handles["m"].inject()
    s.handles["m"].restore()
    # An audit never raises into the run (docs/site/contributing/design/impairments.md#records).
    s.close(raise_errors=True)
    return s


def test_audit_that_raises_never_fails_the_run(tmp_path):
    s = _audited(tmp_path, RaisingAudit({"id": "m"}))
    audit = s.records()[0]["audit"]
    assert audit == {"status": "error", "error": "gauge table unreadable"}
    assert [w for w in s.warning_lines() if "telemetry audit failed" in w] == [
        "impairment m: the telemetry audit failed (gauge table unreadable)"
    ]


def test_non_json_audit_block_is_an_error_and_impairments_json_is_still_written(tmp_path):
    s = _audited(tmp_path, NonJsonAudit({"id": "m"}))
    doc = json.loads((tmp_path / "impairments.json").read_text())
    audit = doc["firings"][0]["audit"]
    assert audit["status"] == "error"
    assert "not JSON serializable" in audit["error"]
    assert sum("telemetry audit failed" in w for w in s.warning_lines()) == 1


def test_context_warn_lands_in_warnings_and_the_record(tmp_path):
    s = _opened(tmp_path, [_manual("m")], {})
    s.set_run_dir(tmp_path)
    s._context().warn("persistence mode is off on h1")
    s.close(raise_errors=True)
    assert "persistence mode is off on h1" in s.warning_lines()
    assert (
        "persistence mode is off on h1"
        in json.loads((tmp_path / "impairments.json").read_text())["warnings"]
    )


def test_facts_are_shared_between_preflight_and_adapters(tmp_path):
    s = _session(tmp_path, [_manual("m")], {})
    s._context().facts["k"] = "v"
    assert s._context().facts["k"] == "v"


def _ledgerless(specs, store, **kw):
    return ImpairmentSession(
        specs,
        topology=None,
        ledger=None,
        run_id="r",
        registry=_reg(store),
        event_fidelity={},
        callback_run=True,
        **kw,
    )


def test_a_session_without_a_ledger_still_preflights_the_ones_it_is_given(tmp_path):
    other = _ledger(tmp_path)
    other.add(LedgerEntry("a", "tests.fake", {"target": {}}, 1, Owner.current("old")))
    _ledgerless([], {}).preflight()
    with pytest.raises(DanglingImpairments):
        _ledgerless([], {}, preflight_ledgers=[other]).preflight()


def test_opening_a_session_without_a_ledger_is_refused(tmp_path):
    s = _ledgerless([_manual("a")], {})
    s.preflight()
    s.validate()
    with pytest.raises(ImpairmentError, match="needs a ledger"):
        s.open()


# --- cancel hooks: a failed fire stops the workload early ---


def test_failed_timed_inject_calls_each_cancel_hook_once(tmp_path):
    store = {
        "a": FakeImpairment({"id": "a"}, fail_inject=True),
        "b": FakeImpairment({"id": "b"}, fail_inject=True),
    }
    s = _session(tmp_path, [_timed("a"), _timed("b")], store)
    first: list[str] = []
    second: list[str] = []
    s.add_cancel_hook(first.append)  # before open(): the CLI registers at runner_factory time
    s.add_cancel_hook(second.append)
    s.preflight()
    s.validate()
    s.open()
    assert s.workload_cancelled is None
    s.events.publish_lifecycle("run_start")  # both fire inline, both fail
    assert len(first) == 1 and "inject failed" in first[0]
    assert second == first
    assert s.workload_cancelled == first[0]
    with pytest.raises(ImpairmentError, match="inject failed"):
        s.close(raise_errors=True)


def test_driver_thread_inject_failure_calls_the_cancel_hook(tmp_path):
    store = {"a": FakeImpairment({"id": "a"}, fail_inject=True)}
    s = _opened(tmp_path, [_timed("a", offset=0.02, hold=0.05)], store)
    called = threading.Event()
    s.add_cancel_hook(lambda _reason: called.set())
    s.events.publish_lifecycle("run_start")
    assert called.wait(5)
    with pytest.raises(ImpairmentError):
        s.close(raise_errors=True)


def test_a_hook_registered_after_the_failure_is_called_at_once(tmp_path):
    store = {"a": FakeImpairment({"id": "a"}, fail_inject=True)}
    s = _opened(tmp_path, [_timed("a")], store)
    s.events.publish_lifecycle("run_start")
    late: list[str] = []
    s.add_cancel_hook(late.append)
    assert len(late) == 1 and "inject failed" in late[0]
    s.close(raise_errors=False)


def test_a_raising_cancel_hook_does_not_stop_the_others(tmp_path, caplog):
    store = {"a": FakeImpairment({"id": "a"}, fail_inject=True)}
    s = _opened(tmp_path, [_timed("a")], store)

    def broken(_reason: str) -> None:
        raise RuntimeError("hook broke")

    after: list[str] = []
    s.add_cancel_hook(broken)
    s.add_cancel_hook(after.append)
    with caplog.at_level(logging.ERROR):
        s.events.publish_lifecycle("run_start")
    assert len(after) == 1
    assert "impairment_cancel_hook_failed" in caplog.text
    with pytest.raises(ImpairmentError, match="inject failed"):  # the inject error, not the hook's
        s.close(raise_errors=True)


def test_no_failure_never_cancels(tmp_path):
    store: dict = {}
    s = _opened(tmp_path, [_timed("a", hold=0.01)], store)
    called: list[str] = []
    s.add_cancel_hook(called.append)
    s.events.publish_lifecycle("run_start")
    s.close(raise_errors=True)
    assert called == [] and s.workload_cancelled is None


def test_a_failed_manual_inject_cancels_nothing(tmp_path):
    store = {"m": FakeImpairment({"id": "m"}, fail_inject=True)}
    s = _opened(tmp_path, [_manual("m")], store)
    called: list[str] = []
    s.add_cancel_hook(called.append)
    with pytest.raises(ImpairmentError, match="inject failed"):  # the trial sees it itself
        s.handles["m"].inject()
    assert called == [] and s.workload_cancelled is None
    s.close(raise_errors=False)
