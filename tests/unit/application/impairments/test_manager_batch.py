"""ImpairmentManager.fire_many / release_many: one lock, concurrent device calls."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from fabricgym._application.impairments.ledger import Ledger, Owner
from fabricgym._application.impairments.manager import ImpairmentError, ImpairmentManager
from fabricgym._domain.impairments.registry import ActionRecord
from fabricgym._domain.impairments.spec import ImpairmentSpec
from tests.impairment_fakes import FakeClock, FakeImpairment, fake_definition

pytestmark = pytest.mark.unit

# A serial implementation would leave the first caller waiting at the barrier
# until this expires; it then raises BrokenBarrierError, so the test fails
# instead of hanging.
_BARRIER_TIMEOUT_S = 5.0


def _batch_mgr(tmp_path, names=("a", "b", "c"), *, trigger=None, adapters=None, **kw):
    clock = FakeClock()
    if adapters is None:
        adapters = {n: FakeImpairment({"id": n}, clock=clock) for n in names}
    specs = [ImpairmentSpec(name=n, kind="fake", target={"id": n}, trigger=trigger) for n in names]
    ledger = Ledger(tmp_path / "fabric", "f")
    m = ImpairmentManager(
        specs,
        {n: fake_definition() for n in names},
        adapters,
        ledger,
        Owner.current("r"),
        clock,
        **kw,
    )
    return m, adapters, ledger


def _at_barrier(barrier: threading.Barrier, method: Any) -> Any:
    def wrapped(*a: Any, **k: Any) -> Any:
        barrier.wait()
        return method(*a, **k)

    return wrapped


# --- concurrency is real ---


def test_injects_run_concurrently(tmp_path):
    m, adapters, ledger = _batch_mgr(tmp_path)
    barrier = threading.Barrier(3, timeout=_BARRIER_TIMEOUT_S)
    for a in adapters.values():
        a.inject = _at_barrier(barrier, a.inject)  # type: ignore[method-assign]
    m.fire_many(["a", "b", "c"])
    assert m.held() == ["a", "b", "c"]
    assert all(r.fired for r in m.records())
    assert sorted(e.name for e in ledger.entries()) == ["a", "b", "c"]


def test_prepares_run_concurrently(tmp_path):
    m, adapters, _ledger = _batch_mgr(tmp_path)
    barrier = threading.Barrier(3, timeout=_BARRIER_TIMEOUT_S)
    for a in adapters.values():
        a.prepare = _at_barrier(barrier, a.prepare)  # type: ignore[method-assign]
    m.fire_many(["a", "b", "c"])
    assert all(a.prepare_calls == 1 for a in adapters.values())
    assert all(r.fired for r in m.records())


def test_every_ledger_entry_is_written_before_any_inject(tmp_path):
    m, adapters, ledger = _batch_mgr(tmp_path)
    seen: list[int] = []
    for a in adapters.values():
        orig = a.inject
        a.inject = (  # type: ignore[method-assign]
            lambda orig=orig: (seen.append(len(ledger.entries())), orig())[1]
        )
    m.fire_many(["a", "b", "c"])
    assert seen == [3, 3, 3]


def test_releases_run_concurrently_and_clear_the_ledger(tmp_path):
    m, adapters, ledger = _batch_mgr(tmp_path)
    m.fire_many(["a", "b", "c"])
    barrier = threading.Barrier(3, timeout=_BARRIER_TIMEOUT_S)
    for a in adapters.values():
        a.restore = _at_barrier(barrier, a.restore)  # type: ignore[method-assign]
    m.release_many(["a", "b", "c"])
    assert m.held() == []
    assert ledger.entries() == []
    assert all(a.calls == ["inject", "restore", "verify"] for a in adapters.values())


# --- records ---


def test_records_share_scheduled_time_and_carry_their_own_deviation(tmp_path):
    trigger = {"anchor": {"kind": "run_start"}, "tolerance": 0.05}
    m, adapters, _ledger = _batch_mgr(tmp_path, trigger=trigger)
    due = m._clock.now_ns()
    late = {"a": 0, "b": 20_000_000, "c": 80_000_000}
    for n, a in adapters.items():
        a.inject = (  # type: ignore[method-assign]
            lambda d=late[n]: ActionRecord(started_ns=due, completed_ns=due + d, detail="inject")
        )
    m.fire_many(["a", "b", "c"], scheduled_ns=due)
    recs = {r.name: r for r in m.records()}
    assert {r.scheduled_ns for r in recs.values()} == {due}
    assert {n: r.deviation_ns for n, r in recs.items()} == late
    assert {n: r.outside_window for n, r in recs.items()} == {"a": False, "b": False, "c": True}


def test_records_carry_a_batch_marker(tmp_path):
    m, _adapters, _ledger = _batch_mgr(tmp_path)
    m.fire_many(["a", "b", "c"])
    dicts = [r.to_dict() for r in m.records()]
    ids = {d["batch"]["id"] for d in dicts}
    assert len(ids) == 1 and next(iter(ids))
    assert all(d["batch"]["names"] == ["a", "b", "c"] for d in dicts)
    m.release_many(["a", "b", "c"])
    m.fire_many(["a", "b"])
    second = [r.to_dict()["batch"] for r in m.records()[3:]]
    assert second[0]["names"] == ["a", "b"] and second[0]["id"] not in ids


def test_spans_carry_the_batch_id(tmp_path):
    from fabricgym._application.impairments.spans import firing_spans

    m, _adapters, _ledger = _batch_mgr(tmp_path)
    m.fire_many(["a", "b"])
    m.fire("c")
    m.close()
    specs = {s.name: s for s in m._specs.values()}
    spans = firing_spans(m.records(), specs, close_ns=m._clock.now_ns())
    ids = [s.attributes.get("impairment.batch.id") for s in spans]
    assert ids[0] and ids[0] == ids[1] and ids[2] is None


def test_single_name_batch_is_a_plain_fire(tmp_path):
    m, _adapters, _ledger = _batch_mgr(tmp_path)
    m.fire_many(["a"])
    m.fire("b")
    a, b = (r.to_dict() for r in m.records())
    assert a["batch"] is None and b["batch"] is None
    assert {k: v for k, v in a.items() if k != "name"} == {
        k: v for k, v in b.items() if k != "name"
    }


# --- validation: before any prepare ---


@pytest.mark.parametrize(
    ("setup", "names", "match"),
    [
        (lambda m: m.fire("b"), ["a", "b"], "'b' is already held"),
        (lambda m: None, ["a", "b", "a"], "'a' is listed twice"),
        (lambda m: m.close(), ["a", "b"], "closed"),
    ],
)
def test_validation_fails_before_any_prepare(tmp_path, setup, names, match):
    m, adapters, ledger = _batch_mgr(tmp_path)
    setup(m)
    before = {n: a.prepare_calls for n, a in adapters.items()}
    with pytest.raises(ImpairmentError, match=match):
        m.fire_many(names)
    assert {n: a.prepare_calls for n, a in adapters.items()} == before
    assert "inject" not in adapters["a"].calls


def test_unknown_name_fails_before_any_prepare(tmp_path):
    m, adapters, _ledger = _batch_mgr(tmp_path)
    with pytest.raises(KeyError):
        m.fire_many(["a", "nope"])
    assert adapters["a"].prepare_calls == 0


def test_empty_batch_does_nothing(tmp_path):
    m, _adapters, _ledger = _batch_mgr(tmp_path)
    m.fire_many([])
    m.release_many([])
    assert m.records() == []


# --- failure policy (a): restore only the failed injects ---


def test_one_failed_inject_restores_only_it(tmp_path):
    failed: list[tuple[str, str]] = []
    m, adapters, ledger = _batch_mgr(
        tmp_path, on_fire_failed=lambda n, msg: failed.append((n, msg))
    )
    adapters["b"].fail_inject = True
    with pytest.raises(ImpairmentError) as info:
        m.fire_many(["a", "b", "c"])
    msg = str(info.value)
    assert "impairment 'b' inject failed" in msg
    assert "'a'" not in msg and "'c'" not in msg
    assert adapters["b"].calls == ["inject!", "restore", "verify"]
    assert adapters["a"].calls == ["inject"] and adapters["c"].calls == ["inject"]
    assert m.held() == ["a", "c"]
    assert sorted(e.name for e in ledger.entries()) == ["a", "c"]
    recs = {r.name: r for r in m.records()}
    assert recs["a"].fired and recs["c"].fired
    assert not recs["b"].fired and recs["b"].error == "inject: inject failed"
    assert recs["b"].inject_attempted() and recs["b"].verify is not None
    assert [n for n, _ in failed] == ["b"]
    assert failed[0][1] in msg


def test_two_failed_injects_are_both_named(tmp_path):
    failed: list[str] = []
    m, adapters, ledger = _batch_mgr(tmp_path, on_fire_failed=lambda n, _m: failed.append(n))
    adapters["a"].fail_inject = True
    adapters["c"].fail_inject = True
    adapters["c"].fail_restore = True
    with pytest.raises(ImpairmentError) as info:
        m.fire_many(["a", "b", "c"])
    msg = str(info.value)
    assert "impairment 'a' inject failed" in msg
    assert "impairment 'c' inject failed" in msg
    assert "restore after failed inject also failed" in msg
    assert m.held() == ["b"]
    assert sorted(e.name for e in ledger.entries()) == ["b", "c"]  # c's restore failed: kept
    assert sorted(failed) == ["a", "c"]


def test_on_fire_failed_runs_on_the_calling_thread(tmp_path):
    threads: list[threading.Thread] = []
    m, adapters, _ledger = _batch_mgr(
        tmp_path, on_fire_failed=lambda _n, _m: threads.append(threading.current_thread())
    )
    adapters["a"].fail_inject = True
    with pytest.raises(ImpairmentError):
        m.fire_many(["a", "b"])
    assert threads == [threading.current_thread()]


# --- failures before any inject ---


def test_prepare_failure_injects_nothing(tmp_path):
    failed: list[str] = []
    m, adapters, ledger = _batch_mgr(tmp_path, on_fire_failed=lambda n, _m: failed.append(n))

    def boom() -> None:
        raise RuntimeError("cannot read prior state")

    adapters["b"].prepare = boom  # type: ignore[method-assign]
    with pytest.raises(ImpairmentError, match="impairment 'b' prepare failed"):
        m.fire_many(["a", "b", "c"])
    assert all(a.calls == [] for a in adapters.values())
    assert ledger.entries() == [] and m.held() == []
    recs = {r.name: r for r in m.records()}
    assert recs["b"].error == "prepare: cannot read prior state"
    assert recs["a"].error and recs["a"].error.startswith("not injected: ")
    assert "'b'" in recs["a"].error
    assert not any(r.fired or r.inject_attempted() for r in recs.values())
    assert failed == ["b"]


def test_ledger_failure_injects_nothing_and_clears_entries_written(tmp_path):
    m, adapters, ledger = _batch_mgr(tmp_path)
    real_add = ledger.add

    def add(entry):
        if entry.name == "c":
            raise OSError("disk full")
        real_add(entry)

    ledger.add = add  # type: ignore[method-assign]
    with pytest.raises(ImpairmentError, match="impairment 'c' not injected: its ledger entry"):
        m.fire_many(["a", "b", "c"])
    assert all(a.calls == [] for a in adapters.values())
    assert ledger.entries() == [] and m.held() == []
    recs = {r.name: r for r in m.records()}
    assert recs["c"].error == "ledger: disk full"
    assert not any(r.fired or r.inject_attempted() for r in recs.values())


# --- interrupts and close ---


def test_interrupt_in_one_inject_leaves_every_name_held_for_close(tmp_path):
    clock = FakeClock()

    class Interrupted(FakeImpairment):
        def inject(self):
            raise KeyboardInterrupt

    adapters = {
        "a": FakeImpairment({"id": "a"}, clock=clock),
        "b": Interrupted({"id": "b"}),
        "c": FakeImpairment({"id": "c"}, clock=clock, fail_inject=True),
    }
    m, _adapters, ledger = _batch_mgr(tmp_path, adapters=adapters)
    with pytest.raises(KeyboardInterrupt):
        m.fire_many(["a", "b", "c"])
    assert m.held() == ["a", "b", "c"]  # c's failed inject is not restored: close() does it
    assert sorted(e.name for e in ledger.entries()) == ["a", "b", "c"]
    recs = {r.name: r for r in m.records()}
    assert recs["a"].fired
    assert recs["b"].error == "inject interrupted: KeyboardInterrupt"
    assert recs["c"].error == "inject: inject failed"
    assert m.close() == []
    assert ledger.entries() == [] and m.held() == []
    assert adapters["a"].calls == ["inject", "restore", "verify"]
    assert adapters["c"].calls == ["inject!", "restore", "verify"]


def test_interrupt_while_waiting_waits_for_injects_and_leaves_them_held(tmp_path, monkeypatch):
    """A signal raised in the calling thread lets in-flight injects finish first."""
    from fabricgym._application.impairments import manager as manager_mod

    m, adapters, ledger = _batch_mgr(tmp_path)
    release = threading.Event()
    for a in adapters.values():
        orig = a.inject
        a.inject = (  # type: ignore[method-assign]
            lambda orig=orig: (release.wait(_BARRIER_TIMEOUT_S), orig())[1]
        )
    real_wait = manager_mod.futures_wait
    calls = {"n": 0}

    def interrupted_wait(fs, *a, **k):
        calls["n"] += 1
        if calls["n"] == 2:  # the first wait is the prepares'; this one is the injects'
            release.set()
            raise KeyboardInterrupt
        return real_wait(fs, *a, **k)

    monkeypatch.setattr(manager_mod, "futures_wait", interrupted_wait)
    with pytest.raises(KeyboardInterrupt):
        m.fire_many(["a", "b", "c"])
    assert all(a.calls == ["inject"] for a in adapters.values())  # every inject finished
    assert m.held() == ["a", "b", "c"]
    assert len(ledger.entries()) == 3
    assert m.close() == []
    assert ledger.entries() == []


def test_close_after_a_batch_restores_everything(tmp_path):
    m, adapters, ledger = _batch_mgr(tmp_path)
    m.fire_many(["a", "b", "c"])
    assert m.close() == []
    assert all(a.calls == ["inject", "restore", "verify"] for a in adapters.values())
    assert ledger.entries() == []


def test_close_waits_for_a_batch_in_flight(tmp_path):
    m, adapters, ledger = _batch_mgr(tmp_path)
    started = threading.Barrier(4, timeout=_BARRIER_TIMEOUT_S)
    go = threading.Event()
    for a in adapters.values():
        orig = a.inject
        a.inject = (  # type: ignore[method-assign]
            lambda orig=orig: (started.wait(), go.wait(_BARRIER_TIMEOUT_S), orig())[2]
        )
    t = threading.Thread(target=m.fire_many, args=(["a", "b", "c"],))
    t.start()
    started.wait()  # every inject is in flight
    closer = threading.Thread(target=m.close)
    closer.start()
    closer.join(0.2)
    assert closer.is_alive()  # blocked on the action lock behind the batch
    go.set()
    t.join(_BARRIER_TIMEOUT_S)
    closer.join(_BARRIER_TIMEOUT_S)
    assert all(a.calls == ["inject", "restore", "verify"] for a in adapters.values())
    assert ledger.entries() == [] and m.held() == []
    with pytest.raises(ImpairmentError, match="closed"):
        m.fire_many(["a", "b"])


# --- release_many ---


def test_release_many_skips_names_not_held(tmp_path):
    m, adapters, _ledger = _batch_mgr(tmp_path)
    m.fire_many(["a", "b"])
    m.release_many(["a", "b", "c"], note="released together")
    assert adapters["c"].calls == []
    recs = {r.name: r for r in m.records()}
    assert recs["a"].note == "released together" and recs["b"].note == "released together"


def test_release_many_partial_failure_keeps_that_entry_and_names_it(tmp_path):
    m, adapters, ledger = _batch_mgr(tmp_path)
    m.fire_many(["a", "b", "c"])
    adapters["b"].fail_restore = True
    with pytest.raises(ImpairmentError) as info:
        m.release_many(["a", "b", "c"])
    msg = str(info.value)
    assert "impairment 'b' restore failed" in msg and "fabricgym impairments recover" in msg
    assert "'a'" not in msg and "'c'" not in msg
    assert [e.name for e in ledger.entries()] == ["b"]
    assert m.held() == []  # a failed restore is not retried at close(), as with release()
    assert adapters["a"].calls[-1] == "verify" and adapters["c"].calls[-1] == "verify"


def test_release_many_records_scope_end_wait(tmp_path):
    trigger = {"anchor": {"kind": "run_start"}, "tolerance": 0.05, "hold": 10.0}
    m, _adapters, _ledger = _batch_mgr(tmp_path, ("a", "b"), trigger=trigger)
    due = m._clock.now_ns()
    m.fire_many(["a", "b"], scheduled_ns=due)
    m._clock.advance(2.0)  # type: ignore[attr-defined]
    end = m._clock.now_ns()
    m.release_many(["a", "b"], scope_end_ns=end)
    for r in m.records():
        assert r.cut_short and r.achieved_hold_s == pytest.approx(2.0)
        assert r.next_scope_wait_ns == 0


# --- a restore that succeeds but cannot clear its ledger entry ---


def _remove_fails_for(ledger, *bad):
    real_remove = ledger.remove

    def remove(name):
        if name in bad:
            raise OSError("disk gone")
        real_remove(name)

    ledger.remove = remove  # type: ignore[method-assign]


def test_release_propagates_a_ledger_clear_failure_as_before(tmp_path):
    m, adapters, ledger = _batch_mgr(tmp_path, ("a",))
    m.fire("a")
    _remove_fails_for(ledger, "a")
    with pytest.raises(OSError, match="disk gone"):
        m.release("a")
    assert adapters["a"].calls == ["inject", "restore", "verify"]
    assert [e.name for e in ledger.entries()] == ["a"]


def test_release_many_names_a_ledger_clear_failure(tmp_path):
    m, _adapters, ledger = _batch_mgr(tmp_path)
    m.fire_many(["a", "b", "c"])
    _remove_fails_for(ledger, "b")
    with pytest.raises(ImpairmentError) as info:
        m.release_many(["a", "b", "c"])
    msg = str(info.value)
    assert "impairment 'b' was restored, but its ledger entry could not be cleared" in msg
    assert "disk gone" in msg and "'a'" not in msg and "'c'" not in msg
    assert [e.name for e in ledger.entries()] == ["b"]


def test_fire_propagates_a_ledger_clear_failure_after_a_failed_inject_as_before(tmp_path):
    failed: list[str] = []
    m, adapters, ledger = _batch_mgr(
        tmp_path, ("a",), on_fire_failed=lambda n, _m: failed.append(n)
    )
    adapters["a"].fail_inject = True
    _remove_fails_for(ledger, "a")
    with pytest.raises(OSError, match="disk gone") as info:
        m.fire("a")
    assert isinstance(info.value.__context__, RuntimeError)  # the inject's error
    assert failed == []
    assert [e.name for e in ledger.entries()] == ["a"]


def test_fire_many_names_a_ledger_clear_failure_after_a_failed_inject(tmp_path):
    failed: list[str] = []
    m, adapters, ledger = _batch_mgr(tmp_path, on_fire_failed=lambda n, _m: failed.append(n))
    adapters["b"].fail_inject = True
    _remove_fails_for(ledger, "b")
    with pytest.raises(ImpairmentError) as info:
        m.fire_many(["a", "b", "c"])
    msg = str(info.value)
    assert "impairment 'b' inject failed" in msg
    assert "its ledger entry could not be cleared" in msg and "disk gone" in msg
    assert failed == ["b"]
    assert sorted(e.name for e in ledger.entries()) == ["a", "b", "c"]
    assert m.held() == ["a", "c"]


def test_release_many_logs_restore_errors_before_an_interrupt(tmp_path, caplog):
    clock = FakeClock()

    class Interrupted(FakeImpairment):
        def restore(self):
            raise KeyboardInterrupt

    adapters = {
        "a": Interrupted({"id": "a"}),
        "b": FakeImpairment({"id": "b"}, clock=clock, fail_restore=True),
    }
    m, _adapters, _ledger = _batch_mgr(tmp_path, ("a", "b"), adapters=adapters)
    m.fire_many(["a", "b"])
    with caplog.at_level("ERROR"), pytest.raises(KeyboardInterrupt):
        m.release_many(["a", "b"])
    logged = [r for r in caplog.records if r.message == "impairment_restore_failed"]
    assert len(logged) == 1 and "impairment 'b' restore failed" in logged[0].detail
    assert m.held() == ["a"]
