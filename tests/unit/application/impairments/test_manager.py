from typing import Any, Callable

import pytest

from fabricgym._application.impairments.events import RunEvent
from fabricgym._application.impairments.ledger import Ledger, LedgerEntry, Owner
from fabricgym._application.impairments.manager import ImpairmentError, ImpairmentManager
from fabricgym._domain.impairments.registry import ActionFailed, ActionRecord, TargetResult
from fabricgym._domain.impairments.spec import ImpairmentSpec
from tests.impairment_fakes import FakeClock, FakeImpairment, fake_definition

pytestmark = pytest.mark.unit


def _mgr(tmp_path, *, trigger=None, adapter=None, on_fire_failed=None, **adapter_flags):
    clock = FakeClock()
    if adapter is None:
        adapter = FakeImpairment({"id": "a"}, clock=clock, **adapter_flags)
    spec = ImpairmentSpec(name="a", kind="fake", target={"id": "a"}, trigger=trigger)
    ledger = Ledger(tmp_path / "fabric", "f")
    kw = {} if on_fire_failed is None else {"on_fire_failed": on_fire_failed}
    m = ImpairmentManager(
        [spec], {"a": fake_definition()}, {"a": adapter}, ledger, Owner.current("r"), clock, **kw
    )
    return m, adapter, ledger


def test_ledger_written_before_inject_and_cleared_after_verify(tmp_path):
    m, adapter, ledger = _mgr(tmp_path)
    seen_in_ledger_at_inject = []
    orig = adapter.inject
    adapter.inject = lambda: (seen_in_ledger_at_inject.append(len(ledger.entries())), orig())[1]
    m.fire("a")
    assert seen_in_ledger_at_inject == [1]
    assert m.is_held("a")
    m.release("a")
    assert adapter.calls == ["inject", "restore", "verify"]
    assert ledger.entries() == []


def test_inject_failure_attempts_restore_and_raises(tmp_path):
    m, adapter, ledger = _mgr(tmp_path, fail_inject=True)
    with pytest.raises(ImpairmentError, match="inject failed"):
        m.fire("a")
    assert adapter.calls == ["inject!", "restore", "verify"]
    assert ledger.entries() == []


def test_restore_failure_keeps_entry(tmp_path):
    m, adapter, ledger = _mgr(tmp_path, fail_restore=True)
    m.fire("a")
    with pytest.raises(ImpairmentError, match="fabricgym impairments recover"):
        m.release("a")
    assert [e.name for e in ledger.entries()] == ["a"]


def test_verify_failure_keeps_entry(tmp_path):
    m, _adapter, ledger = _mgr(tmp_path, fail_verify=True)
    m.fire("a")
    with pytest.raises(ImpairmentError):
        m.release("a")
    assert [e.name for e in ledger.entries()] == ["a"]


def test_close_restores_held_and_returns_errors(tmp_path):
    m, adapter, _ = _mgr(tmp_path)
    m.fire("a")
    assert m.close() == []
    assert adapter.calls[-2:] == ["restore", "verify"]


def test_close_reports_restore_error_without_raising(tmp_path):
    m, _a, ledger = _mgr(tmp_path, fail_restore=True)
    m.fire("a")
    errs = m.close()
    assert errs and "restore failed" in errs[0]
    assert ledger.entries()


def test_warning_lines(tmp_path):
    m, _a, _l = _mgr(tmp_path)
    m.record_not_fired("a")
    assert m.warning_lines() == ["impairment a never fired: its anchor did not arrive"]


def test_record_has_deviation_and_window(tmp_path):
    m, _a, _l = _mgr(tmp_path)
    m.fire("a", scheduled_ns=m._clock.now_ns() - 10_000_000)  # 10 ms late
    m.release("a")
    rec = m.records()[0]
    assert rec.fired and rec.deviation_ns == 10_000_000


# --- R5-PREPARE: prior state reaches the on-disk ledger before inject ---


class _PriorStateImpairment(FakeImpairment):
    """restore_spec() carries state that only prepare() reads."""

    prior: Any = None

    def prepare(self) -> None:
        super().prepare()
        self.prior = {"admin_up": True}

    def restore_spec(self) -> dict[str, Any]:
        return {"target": self.target, "prior": self.prior}


def test_prepare_state_is_in_the_ledger_before_inject(tmp_path):
    clock = FakeClock()
    adapter = _PriorStateImpairment({"id": "a"}, clock=clock)
    m, _a, ledger = _mgr(tmp_path, adapter=adapter)
    on_disk_at_inject: list[dict[str, Any]] = []
    orig: Callable[[], ActionRecord] = adapter.inject

    def inject() -> ActionRecord:
        on_disk_at_inject.extend(e.restore_spec for e in Ledger(ledger.fabric_dir, "f").entries())
        return orig()

    adapter.inject = inject  # type: ignore[method-assign]
    m.fire("a")
    assert adapter.prepare_calls == 1
    assert on_disk_at_inject == [{"target": {"id": "a"}, "prior": {"admin_up": True}}]


class _NoPrepare:
    """An adapter with no prior state omits prepare() entirely."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def _rec(self, what: str) -> ActionRecord:
        self.calls.append(what)
        return ActionRecord(started_ns=0, completed_ns=0, detail=what)

    def inject(self) -> ActionRecord:
        return self._rec("inject")

    def restore(self) -> ActionRecord:
        return self._rec("restore")

    def verify(self) -> ActionRecord:
        return self._rec("verify")

    def restore_spec(self) -> dict[str, Any]:
        return {"target": {"id": "a"}}


def test_adapter_without_prepare_still_fires(tmp_path):
    adapter = _NoPrepare()
    m, _a, ledger = _mgr(tmp_path, adapter=adapter)
    m.fire("a")
    m.release("a")
    assert adapter.calls == ["inject", "restore", "verify"]
    assert ledger.entries() == []


def test_prepare_failure_changes_nothing(tmp_path):
    m, adapter, ledger = _mgr(tmp_path)

    def boom() -> None:
        raise RuntimeError("target unreachable")

    adapter.prepare = boom  # type: ignore[method-assign]
    with pytest.raises(ImpairmentError, match="prepare failed: target unreachable"):
        m.fire("a")
    assert adapter.calls == []
    assert ledger.entries() == []
    assert not m.is_held("a")
    (rec,) = m.records()
    assert rec.fired is False and rec.error and "prepare" in rec.error


# --- R5-HELD: a second fire while held is an ImpairmentError ---


def test_fire_while_held_raises_impairment_error(tmp_path):
    m, adapter, ledger = _mgr(tmp_path)
    m.fire("a")
    with pytest.raises(ImpairmentError, match="already held"):
        m.fire("a")
    assert adapter.calls == ["inject"]
    assert adapter.prepare_calls == 1
    assert [e.name for e in ledger.entries()] == ["a"]
    assert len(m.records()) == 1


# --- R5-FIRED: a failed inject is not a successful fire ---


def test_failed_inject_record_is_not_fired_and_carries_error(tmp_path):
    m, _a, _l = _mgr(tmp_path, fail_inject=True)
    with pytest.raises(ImpairmentError):
        m.fire("a")
    (rec,) = m.records()
    assert rec.fired is False
    assert rec.error and rec.error.startswith("inject: inject failed")
    assert rec.restore is not None and rec.verify is not None
    # The run fails on this at close(); it is not a "never fired" warning.
    assert m.warning_lines() == []


# --- R5-WARN: overlap and outside-window lines; multi-target inject failure ---


def test_warning_line_for_skipped_overlap(tmp_path):
    m, _a, _l = _mgr(tmp_path)
    m.record_skip("a", RunEvent("trial_start", {"trial": 1}, 5))
    (rec,) = m.records()
    assert rec.skipped_overlap and rec.anchor == {
        "kind": "trial_start",
        "levels": {"trial": 1},
        "observed_ns": 5,
    }
    assert m.warning_lines() == ["impairment a skipped a firing: still held from the last one"]


def test_warning_line_for_outside_window(tmp_path):
    trigger = {"anchor": {"kind": "run_start"}, "tolerance": 0.05}
    m, _a, _l = _mgr(tmp_path, trigger=trigger)
    m.fire("a", scheduled_ns=m._clock.now_ns() - 480_000_000)
    assert m.records()[0].outside_window is True
    assert m.warning_lines() == [
        "impairment a fired 480 ms after its scheduled time; tolerance 50 ms"
    ]


def test_within_window_has_no_warning_line(tmp_path):
    trigger = {"anchor": {"kind": "run_start"}, "tolerance": 0.05}
    m, _a, _l = _mgr(tmp_path, trigger=trigger)
    m.fire("a", scheduled_ns=m._clock.now_ns() - 49_000_000)
    assert m.records()[0].outside_window is False
    assert m.warning_lines() == []


def test_warning_line_for_anchor_seen_but_never_due(tmp_path):
    m, _a, _l = _mgr(tmp_path)
    m.record_not_fired("a", anchor=RunEvent("trial_start", {"trial": 0}, 5))
    (rec,) = m.records()
    assert rec.fired is False and rec.anchor is not None
    assert m.warning_lines() == [
        "impairment a never fired: its trial or the run ended before it was due"
    ]


class _TwoTargets:
    """One impairment over two targets; the second target fails on inject."""

    def __init__(self) -> None:
        self.impaired = {"t1": False, "t2": False}
        self.calls: list[str] = []

    def _rec(self, what: str) -> ActionRecord:
        self.calls.append(what)
        return ActionRecord(started_ns=0, completed_ns=0, detail=what)

    def inject(self) -> ActionRecord:
        self.impaired["t1"] = True
        self.calls.append("inject t1")
        raise RuntimeError("t2 unreachable")

    def restore(self) -> ActionRecord:
        for t in self.impaired:
            self.impaired[t] = False
        return self._rec("restore t1,t2")

    def verify(self) -> ActionRecord:
        assert not any(self.impaired.values())
        return self._rec("verify")

    def restore_spec(self) -> dict[str, Any]:
        return {"target": {"id": "a"}}


def test_partial_multi_target_inject_restores_every_target(tmp_path):
    adapter = _TwoTargets()
    m, _a, ledger = _mgr(tmp_path, adapter=adapter)
    with pytest.raises(ImpairmentError, match="t2 unreachable"):
        m.fire("a")
    assert adapter.calls == ["inject t1", "restore t1,t2", "verify"]
    assert adapter.impaired == {"t1": False, "t2": False}
    assert ledger.entries() == []
    assert not m.is_held("a")


class _TwoHosts(_TwoTargets):
    """h1 applies, h2 fails: the adapter raises ActionFailed carrying both hosts."""

    def __init__(self, *, fail_restore: bool = False) -> None:
        super().__init__()
        self.fail_restore = fail_restore

    @staticmethod
    def _two(h1: str, h2_ok: bool, h2: str) -> ActionRecord:
        return ActionRecord(
            started_ns=1,
            completed_ns=4,
            per_target={
                "h1": TargetResult(1, 2, True, h1),
                "h2": TargetResult(1, 4, h2_ok, h2),
            },
        )

    def inject(self) -> ActionRecord:
        self.impaired["t1"] = True
        raise ActionFailed("h2: unreachable", self._two("applied", False, "h2: unreachable"))

    def restore(self) -> ActionRecord:
        if self.fail_restore:
            raise ActionFailed(
                "h2: unreachable",
                self._two("deadman_fired (restore unit exited)", False, "h2: unreachable"),
            )
        return super().restore()


def test_two_host_inject_failure_keeps_every_hosts_record(tmp_path):
    m, _a, _l = _mgr(tmp_path, adapter=_TwoHosts())
    with pytest.raises(ImpairmentError, match="h2: unreachable"):
        m.fire("a")
    (rec,) = m.records()
    assert rec.fired is False and rec.inject_attempted()
    assert rec.inject is not None
    assert rec.inject["per_target"]["h1"] == {
        "started_ns": 1,
        "completed_ns": 2,
        "ok": True,
        "detail": "applied",
    }
    assert rec.inject["per_target"]["h2"]["ok"] is False
    assert rec.restore is not None and rec.verify is not None


def test_two_host_restore_failure_keeps_the_successful_hosts_deadman_note(tmp_path):
    m, _a, ledger = _mgr(tmp_path, adapter=_TwoHosts(fail_restore=True))
    with pytest.raises(ImpairmentError, match="h2: unreachable"):
        m.fire("a")
    (rec,) = m.records()
    assert rec.restore is not None and rec.verify is None
    assert "deadman_fired" in rec.restore["per_target"]["h1"]["detail"]
    assert [e.name for e in ledger.entries()] == ["a"]
    assert any("dead-man restore fired" in line for line in m.warning_lines())


def test_inject_failure_with_failed_restore_keeps_entry_and_says_so(tmp_path):
    m, _a, ledger = _mgr(tmp_path, fail_inject=True, fail_restore=True)
    with pytest.raises(ImpairmentError, match="restore after failed inject also failed"):
        m.fire("a")
    assert [e.name for e in ledger.entries()] == ["a"]


# --- fix round 1: a ledger write failure is recorded and raised as ImpairmentError ---


def test_ledger_add_failure_is_recorded_and_raised(tmp_path):
    m, adapter, ledger = _mgr(tmp_path)
    stale = LedgerEntry("a", "tests.fake", {"target": {"id": "a"}}, 1, Owner("h", 1, "s", "old"))
    ledger.add(stale)
    with pytest.raises(ImpairmentError, match="ledger entry could not be written"):
        m.fire("a")
    assert adapter.calls == []
    assert not m.is_held("a")
    assert ledger.entries() == [stale]
    (rec,) = m.records()
    assert rec.fired is False and rec.error and rec.error.startswith("ledger: ")


def test_release_note_is_kept_on_the_record_and_warned(tmp_path):
    m, _a, _l = _mgr(tmp_path)
    m.fire("a")
    m.release("a", note="was released early: reasons")
    (rec,) = m.records()
    assert rec.note == "was released early: reasons" and rec.verify is not None
    assert m.warning_lines() == ["impairment a was released early: reasons"]


# --- fix round 1 (task 7 review) ---


def test_fire_after_close_raises_and_changes_nothing(tmp_path):
    m, adapter, ledger = _mgr(tmp_path)
    assert m.close() == []
    with pytest.raises(ImpairmentError, match="closed"):
        m.fire("a")
    assert adapter.calls == []
    assert ledger.entries() == []
    assert m.records() == []


def test_interrupt_inside_inject_stays_held_for_close(tmp_path):
    class Interrupted(FakeImpairment):
        def inject(self):
            raise KeyboardInterrupt

    m, adapter, ledger = _mgr(tmp_path, adapter=Interrupted({"id": "a"}))
    with pytest.raises(KeyboardInterrupt):
        m.fire("a")
    assert m.is_held("a")
    (rec,) = m.records()
    assert not rec.fired and rec.inject is None
    assert rec.error == "inject interrupted: KeyboardInterrupt"
    assert m.close() == []
    assert adapter.calls == ["restore", "verify"]
    assert ledger.entries() == []


def test_interrupt_in_one_restore_does_not_abandon_the_others(tmp_path):
    clock = FakeClock()

    class InterruptedRestore(FakeImpairment):
        def restore(self):
            self.calls.append("restore^C")
            raise KeyboardInterrupt

    specs = [ImpairmentSpec(name=n, kind="fake", target={"id": n}) for n in ("a", "b")]
    adapters = {"a": InterruptedRestore({"id": "a"}), "b": FakeImpairment({"id": "b"})}
    ledger = Ledger(tmp_path / "fabric", "f")
    m = ImpairmentManager(
        specs,
        {n: fake_definition() for n in ("a", "b")},
        adapters,
        ledger,
        Owner.current("r"),
        clock,
    )
    m.fire("a")
    m.fire("b")
    with pytest.raises(KeyboardInterrupt):
        m.close()
    assert adapters["b"].calls == ["inject", "restore", "verify"]
    assert m.held() == ["a"]  # interrupted mid-restore: still held, entry kept
    assert [e.name for e in ledger.entries()] == ["a"]


def test_warning_lines_report_a_fired_deadman(tmp_path):
    from fabricgym._domain.impairments.registry import TargetResult

    m, adapter, _l = _mgr(tmp_path)
    adapter.restore = lambda: ActionRecord(  # type: ignore[method-assign]
        1,
        2,
        "",
        {
            "h1": TargetResult(1, 2, True, "deadman_fired"),
            "h2": TargetResult(1, 2, True, "restored"),
        },
    )
    m.fire("a")
    m.release("a")
    assert m.warning_lines() == [
        "impairment a on h1: the host-side dead-man restore fired before the run restored it, "
        "so the real impairment window was shorter than declared"
    ]


def test_close_cuts_short_a_held_firing_at_run_end(tmp_path):
    from tests.unit.application.impairments.helpers import setup_scheduler as _setup_sched

    sch, mgr, adapter, clock = _setup_sched(
        tmp_path, {"anchor": {"kind": "run_start"}, "hold": 30.0, "tolerance": 1}
    )
    sch.on_event(RunEvent("run_start", {}, clock.now_ns()))
    sch.tick(clock.now)
    clock.advance(4.0)
    mgr.close()
    [rec] = mgr.records()
    assert rec.cut_short is True and rec.achieved_hold_s == pytest.approx(4.0)
    assert rec.next_scope_wait_ns is None  # no next scope after the run


# --- the fire-failed hook: how the session learns to stop the workload early ---


def test_failed_inject_calls_the_fire_failed_hook_after_its_restore(tmp_path):
    seen: list[tuple[str, list[str]]] = []
    holder: dict[str, list[str]] = {}
    m, adapter, _l = _mgr(
        tmp_path,
        fail_inject=True,
        on_fire_failed=lambda _n, msg: seen.append((msg, list(holder["calls"]))),
    )
    holder["calls"] = adapter.calls  # the list the adapter appends to
    with pytest.raises(ImpairmentError) as err:
        m.fire("a")
    ((message, calls_then),) = seen
    assert message == str(err.value) and "'a' inject failed" in message
    assert calls_then == ["inject!", "restore", "verify"]  # restored before the hook ran


def test_failed_prepare_calls_the_fire_failed_hook(tmp_path):
    seen: list[str] = []
    m, adapter, _l = _mgr(tmp_path, on_fire_failed=lambda _n, msg: seen.append(msg))

    def boom():
        raise RuntimeError("target unreachable")

    adapter.prepare = boom
    with pytest.raises(ImpairmentError, match="prepare failed"):
        m.fire("a")
    assert len(seen) == 1 and "prepare failed" in seen[0]


def test_successful_fire_and_refusals_never_call_the_fire_failed_hook(tmp_path):
    seen: list[str] = []
    m, _a, _l = _mgr(tmp_path, on_fire_failed=lambda _n, msg: seen.append(msg))
    m.fire("a")
    with pytest.raises(ImpairmentError, match="already held"):
        m.fire("a")
    m.close()
    with pytest.raises(ImpairmentError, match="closed"):
        m.fire("a")
    assert seen == []


def test_a_raising_fire_failed_hook_never_replaces_the_inject_error(tmp_path):
    def hook(_name: str, _msg: str) -> None:
        raise RuntimeError("hook broke")

    m, _a, ledger = _mgr(tmp_path, fail_inject=True, on_fire_failed=hook)
    with pytest.raises(ImpairmentError, match="inject failed"):
        m.fire("a")
    assert ledger.entries() == []
