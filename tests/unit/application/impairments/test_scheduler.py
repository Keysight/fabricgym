import threading

import pytest

from fabricgym._application.impairments.events import RunEvent
from fabricgym._application.impairments.manager import ImpairmentError
from tests.unit.application.impairments.helpers import setup_scheduler

pytestmark = pytest.mark.unit


def _ev(clock, kind, **levels):
    return RunEvent(kind, levels, clock.now_ns())


def test_offset_then_hold(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "run_start"}, "offset": 1.0, "hold": 2.0, "tolerance": 0.1}
    )
    sch.on_event(_ev(clock, "run_start"))
    assert sch.next_due_ns() == clock.now + 1_000_000_000
    clock.advance(1.0)
    sch.tick(clock.now)
    assert adapter.calls == ["inject"]
    clock.advance(2.0)
    sch.tick(clock.now)
    assert adapter.calls == ["inject", "restore", "verify"]


def test_progress_anchor_fires_on_new_value_only(tmp_path):
    sch, _m, adapter, clock = setup_scheduler(
        tmp_path,
        {"anchor": {"kind": "iteration", "match": {"size": 3}}, "hold": 0.1, "tolerance": 1},
    )
    for _ in range(3):  # the same event repeated
        sch.on_event(_ev(clock, "progress", size=3, iteration=7))
        sch.tick(clock.now)
    assert adapter.calls.count("inject") == 1
    clock.advance(0.2)
    sch.tick(clock.now)
    sch.on_event(_ev(clock, "progress", size=3, iteration=8))
    sch.tick(clock.now)
    assert adapter.calls.count("inject") == 2
    sch.on_event(_ev(clock, "progress", size=4, iteration=9))
    sch.tick(clock.now)
    assert adapter.calls.count("inject") == 2  # match no longer holds


def test_pinned_value_fires_once(tmp_path):
    sch, _m, adapter, clock = setup_scheduler(
        tmp_path,
        {"anchor": {"kind": "iteration", "match": {"iteration": 7}}, "hold": 0.1, "tolerance": 1},
    )
    for it in (6, 7, 7, 8):
        sch.on_event(_ev(clock, "progress", iteration=it))
        sch.tick(clock.now)
        clock.advance(0.2)
        sch.tick(clock.now)
    assert adapter.calls.count("inject") == 1


def test_repeated_progress_with_other_events_between_fires_once(tmp_path):
    """A plugin re-emitting 'iteration 7' while it updates fires once, even when
    other run events (and the hold expiring) land between the repeats."""
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "iteration"}, "hold": 0.1, "tolerance": 1}
    )
    for other in ("trial_end", "run_start", None):
        sch.on_event(_ev(clock, "progress", iteration=7))
        sch.tick(clock.now)
        if other:
            sch.on_event(_ev(clock, other))
        clock.advance(0.2)
        sch.tick(clock.now)
    assert adapter.calls.count("inject") == 1
    assert not any(r.skipped_overlap for r in mgr.records())


def test_each_trial_is_a_new_progress_instance(tmp_path):
    sch, _m, adapter, clock = setup_scheduler(
        tmp_path,
        {"anchor": {"kind": "iteration", "match": {"iteration": 7}}, "hold": 0.1, "tolerance": 1},
    )
    for trial in (0, 1):
        sch.on_event(_ev(clock, "trial_start", trial=trial))
        sch.on_event(_ev(clock, "progress", iteration=7))
        sch.tick(clock.now)
        clock.advance(0.2)
        sch.tick(clock.now)
        sch.on_event(_ev(clock, "trial_end", trial=trial))
        sch.tick(clock.now)
    assert adapter.calls.count("inject") == 2


def test_overlap_skipped_and_recorded(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "trial_start"}, "hold": 10.0, "tolerance": 1}
    )
    sch.on_event(_ev(clock, "trial_start", trial=0))
    sch.tick(clock.now)
    clock.advance(1.0)
    sch.on_event(_ev(clock, "trial_start", trial=1))
    sch.tick(clock.now)
    assert adapter.calls.count("inject") == 1
    assert any(r.skipped_overlap for r in mgr.records())


def test_no_hold_releases_at_trial_end(tmp_path):
    sch, _m, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "trial_start"}, "tolerance": 1}
    )
    sch.on_event(_ev(clock, "trial_start", trial=0))
    sch.tick(clock.now)
    sch.on_event(_ev(clock, "trial_end", trial=0))
    sch.tick(clock.now)
    assert adapter.calls == ["inject", "restore", "verify"]


def test_not_fired_recorded_on_finish(tmp_path):
    sch, mgr, _a, _c = setup_scheduler(
        tmp_path, {"anchor": {"kind": "iteration", "match": {"iteration": 7}}, "tolerance": 1}
    )
    sch.finish()
    rec = mgr.records()
    assert len(rec) == 1 and rec[0].fired is False


def test_outside_window_flagged(tmp_path):
    sch, mgr, _a, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "run_start"}, "offset": 0.0, "hold": 1, "tolerance": 0.01}
    )
    sch.on_event(_ev(clock, "run_start"))
    clock.advance(0.5)
    sch.tick(clock.now)  # driver woke 500 ms late
    assert mgr.records()[0].outside_window is True


# --- R5-FIRED: a failed inject is recorded once ---


def test_failed_inject_is_recorded_once(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "run_start"}, "tolerance": 1}, fail_inject=True
    )
    sch.on_event(_ev(clock, "run_start"))
    with pytest.raises(ImpairmentError, match="inject failed"):
        sch.tick(clock.now)
    sch.finish()
    (rec,) = mgr.records()
    assert rec.fired is False and rec.error is not None
    assert not mgr.is_held("a")
    assert sch.next_due_ns() is None  # no release queued for a failed fire


# --- R5-TRIALEND: a no-hold fire still pending at its trial's end is dropped ---


def test_pending_no_hold_fire_dropped_at_trial_end(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "trial_start"}, "offset": 5.0, "tolerance": 1}
    )
    sch.on_event(_ev(clock, "trial_start", trial=0))
    sch.tick(clock.now)
    clock.advance(1.0)
    sch.on_event(_ev(clock, "trial_end", trial=0))
    clock.advance(10.0)
    sch.tick(clock.now)
    assert adapter.calls == []
    assert not mgr.is_held("a")
    assert sch.next_due_ns() is None
    sch.finish()
    (rec,) = mgr.records()
    assert rec.fired is False and rec.anchor is not None
    assert rec.anchor["kind"] == "trial_start"
    assert mgr.warning_lines() == [
        "impairment a never fired: its trial or the run ended before it was due"
    ]


def test_pending_hold_fire_is_dropped_at_trial_end(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "trial_start"}, "offset": 5.0, "hold": 1, "tolerance": 1}
    )
    sch.on_event(_ev(clock, "trial_start", trial=0))
    sch.on_event(_ev(clock, "trial_end", trial=0))
    clock.advance(5.0)
    sch.tick(clock.now)
    clock.advance(1.0)
    sch.tick(clock.now)
    assert adapter.calls == []
    assert [r.fired for r in mgr.records()] == [False]


def test_run_start_no_hold_fire_is_not_dropped_by_a_trial_end(tmp_path):
    """Only fires anchored inside the ending trial belong to it."""
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "run_start"}, "offset": 5.0, "tolerance": 1}
    )
    sch.on_event(_ev(clock, "run_start"))
    sch.on_event(_ev(clock, "trial_start", trial=0))
    sch.on_event(_ev(clock, "trial_end", trial=0))
    clock.advance(5.0)
    sch.tick(clock.now)
    assert adapter.calls == ["inject"]
    assert mgr.is_held("a")
    sch.on_event(_ev(clock, "trial_start", trial=1))
    sch.on_event(_ev(clock, "trial_end", trial=1))
    sch.tick(clock.now)
    assert mgr.is_held("a")  # run-level: released at close(), not at a trial_end


def test_finish_records_pending_fires_with_their_anchor(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "run_start"}, "offset": 60.0, "tolerance": 1}
    )
    sch.on_event(_ev(clock, "run_start"))
    sch.finish()
    (rec,) = mgr.records()
    assert rec.fired is False and rec.anchor is not None
    assert sch.next_due_ns() is None
    assert adapter.calls == []


def test_finish_after_a_fire_adds_no_record(tmp_path):
    sch, mgr, _a, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "run_start"}, "tolerance": 1}
    )
    sch.on_event(_ev(clock, "run_start"))
    sch.tick(clock.now)
    sch.finish()
    assert [r.fired for r in mgr.records()] == [True]


def test_late_fire_does_not_stretch_hold_end(tmp_path):
    sch, _m, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "run_start"}, "hold": 2.0, "tolerance": 1}
    )
    start = clock.now
    sch.on_event(_ev(clock, "run_start"))
    clock.advance(0.5)
    sch.tick(clock.now)
    assert sch.next_due_ns() == start + 2_000_000_000


def test_lifecycle_anchor_match_on_trial(tmp_path):
    sch, _m, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "trial_start", "match": {"trial": 1}}, "tolerance": 1}
    )
    for trial in (0, 1, 2):
        sch.on_event(_ev(clock, "trial_start", trial=trial))
        sch.tick(clock.now)
        sch.on_event(_ev(clock, "trial_end", trial=trial))
        sch.tick(clock.now)
    assert adapter.calls == ["inject", "restore", "verify"]


# --- fix round 1 ---


def test_trial_end_during_in_flight_inject_releases_at_once(tmp_path):
    """Real threads: a driver's inject blocks while the publisher sends trial_end."""
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "trial_start"}, "offset": 1.0, "tolerance": 5}
    )
    started, go = threading.Event(), threading.Event()
    orig = adapter.inject

    def slow_inject():
        started.set()
        assert go.wait(5)
        return orig()

    adapter.inject = slow_inject
    sch.on_event(_ev(clock, "trial_start", trial=0))
    clock.advance(1.0)
    driver = threading.Thread(target=sch.tick, args=(clock.now,))
    driver.start()
    assert started.wait(5)
    published = threading.Event()

    def publish():
        sch.on_event(_ev(clock, "trial_end", trial=0))
        published.set()

    publisher = threading.Thread(target=publish)
    publisher.start()
    # on_event must not wait for the in-flight inject.
    assert published.wait(2)
    go.set()
    driver.join(5)
    publisher.join(5)
    assert not driver.is_alive()
    sch.tick(clock.now)
    assert not mgr.is_held("a")
    assert adapter.calls == ["inject", "restore", "verify"]
    (rec,) = mgr.records()
    assert rec.fired and rec.note and "its trial ended while the inject was in flight" in rec.note
    assert mgr.warning_lines() == [
        "impairment a was released as soon as it fired: "
        "its trial ended while the inject was in flight"
    ]
    adapter.inject = orig
    sch.on_event(_ev(clock, "trial_start", trial=1))
    clock.advance(1.0)
    sch.tick(clock.now)
    assert mgr.is_held("a")
    assert [(r.fired, r.skipped_overlap) for r in mgr.records()] == [(True, False), (True, False)]
    sch.on_event(_ev(clock, "trial_end", trial=1))
    sch.tick(clock.now)
    assert not mgr.is_held("a")
    assert mgr.records()[1].note is None


def test_finish_records_a_waiting_fire_for_a_name_that_already_fired(tmp_path):
    sch, mgr, _a, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "trial_start"}, "offset": 5.0, "hold": 1, "tolerance": 1}
    )
    sch.on_event(_ev(clock, "trial_start", trial=0))
    clock.advance(5.0)
    sch.tick(clock.now)
    clock.advance(1.0)
    sch.tick(clock.now)
    sch.on_event(_ev(clock, "trial_end", trial=0))
    sch.on_event(_ev(clock, "trial_start", trial=1))
    sch.on_event(_ev(clock, "trial_end", trial=1))
    sch.finish()
    recs = mgr.records()
    assert [r.fired for r in recs] == [True, False]
    assert recs[1].anchor is not None and recs[1].anchor["levels"] == {"trial": 1}
    assert mgr.warning_lines() == [
        "impairment a never fired: its trial or the run ended before it was due"
    ]


def test_run_start_no_hold_is_held_until_close(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "run_start"}, "tolerance": 1}
    )
    sch.on_event(_ev(clock, "run_start"))
    sch.tick(clock.now)
    for trial in (0, 1):
        sch.on_event(_ev(clock, "trial_start", trial=trial))
        sch.tick(clock.now)
        sch.on_event(_ev(clock, "trial_end", trial=trial))
        sch.tick(clock.now)
    assert adapter.calls == ["inject"]
    assert mgr.is_held("a")
    assert mgr.close() == []
    assert adapter.calls == ["inject", "restore", "verify"]


def test_trial_start_no_hold_is_released_at_its_trial_end(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "trial_start"}, "tolerance": 1}
    )
    sch.on_event(_ev(clock, "run_start"))
    sch.on_event(_ev(clock, "trial_start", trial=0))
    sch.tick(clock.now)
    assert mgr.is_held("a")
    sch.on_event(_ev(clock, "trial_end", trial=0))
    sch.tick(clock.now)
    assert not mgr.is_held("a")
    assert adapter.calls == ["inject", "restore", "verify"]
    assert mgr.records()[0].note is None


def test_non_blocking_tick_skips_while_another_tick_is_in_flight(tmp_path):
    """Real threads: tick(blocking=False) returns False instead of waiting."""
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "run_start"}, "hold": 1.0, "tolerance": 5}
    )
    started, go = threading.Event(), threading.Event()
    orig = adapter.inject

    def slow_inject():
        started.set()
        assert go.wait(5)
        return orig()

    adapter.inject = slow_inject
    sch.on_event(_ev(clock, "run_start"))
    driver = threading.Thread(target=sch.tick, args=(clock.now,))
    driver.start()
    assert started.wait(5)
    result: list[bool] = []
    done = threading.Event()

    def other():
        result.append(sch.tick(clock.now, blocking=False))
        done.set()

    threading.Thread(target=other).start()
    assert done.wait(2)
    assert result == [False]
    go.set()
    driver.join(5)
    assert not driver.is_alive()
    assert mgr.is_held("a")
    clock.advance(1.0)
    assert sch.tick(clock.now, blocking=False) is True
    assert not mgr.is_held("a")


def test_held_firing_is_cut_short_at_trial_end(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "trial_start"}, "hold": 10.0, "tolerance": 1}
    )
    adapter.restore_s = 1.5
    sch.on_event(_ev(clock, "trial_start"))
    sch.tick(clock.now)
    clock.advance(2.0)
    sch.on_event(_ev(clock, "trial_end"))
    sch.tick(clock.now)
    assert adapter.calls == ["inject", "restore", "verify"]
    [rec] = mgr.records()
    assert rec.cut_short is True
    assert rec.achieved_hold_s == pytest.approx(2.0)
    assert rec.next_scope_wait_ns == 1_500_000_000
    assert any(
        "cut short after 2.0 s of its 10 s hold" in w and "waited 1.5 s" in w
        for w in mgr.warning_lines()
    )
    clock.advance(20.0)
    sch.tick(clock.now)  # the old hold-expiry release must not act again
    assert adapter.calls.count("restore") == 1


def test_no_hold_firing_at_trial_end_is_not_cut_short(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "trial_start"}, "tolerance": 1}
    )
    sch.on_event(_ev(clock, "trial_start"))
    sch.tick(clock.now)
    sch.on_event(_ev(clock, "trial_end"))
    sch.tick(clock.now)
    [rec] = mgr.records()
    assert rec.cut_short is False and rec.next_scope_wait_ns == 0


def test_pending_held_fire_is_dropped_at_trial_end(tmp_path):
    # A progress anchor, so the next trial's own trial_start cannot re-anchor it.
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "iteration"}, "offset": 5.0, "hold": 2.0, "tolerance": 1}
    )
    sch.on_event(_ev(clock, "trial_start"))
    sch.on_event(_ev(clock, "progress", iteration=1))
    clock.advance(1.0)
    sch.on_event(_ev(clock, "trial_end"))
    sch.on_event(_ev(clock, "trial_start"))
    clock.advance(10.0)
    sch.tick(clock.now)
    assert "inject" not in adapter.calls
    assert [r.fired for r in mgr.records()] == [False]  # recorded as not fired, once


def test_run_anchored_hold_is_not_cut_short_by_a_trial_end(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path,
        {"anchor": {"kind": "run_start"}, "offset": 3.0, "hold": 30.0, "tolerance": 5},
    )
    sch.on_event(_ev(clock, "run_start"))
    sch.on_event(_ev(clock, "trial_start"))
    clock.advance(3.0)
    sch.tick(clock.now)
    clock.advance(1.0)
    sch.on_event(_ev(clock, "trial_end"))
    sch.tick(clock.now)
    assert adapter.calls == ["inject"] and mgr.is_held("a")
    clock.advance(30.0)
    sch.tick(clock.now)
    assert adapter.calls == ["inject", "restore", "verify"]
    assert mgr.records()[0].cut_short is False


def test_trial_end_during_in_flight_held_inject_cuts_it_short(tmp_path):
    """Real threads, as the no-hold in-flight test: the hold must not outlive the trial."""
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path,
        {"anchor": {"kind": "trial_start"}, "offset": 1.0, "hold": 30.0, "tolerance": 5},
    )
    started, go = threading.Event(), threading.Event()
    orig = adapter.inject

    def slow_inject():
        started.set()
        assert go.wait(5)
        return orig()

    adapter.inject = slow_inject
    sch.on_event(_ev(clock, "trial_start", trial=0))
    clock.advance(1.0)
    driver = threading.Thread(target=sch.tick, args=(clock.now,))
    driver.start()
    assert started.wait(5)
    clock.advance(1.0)
    publisher = threading.Thread(target=sch.on_event, args=(_ev(clock, "trial_end", trial=0),))
    publisher.start()
    publisher.join(2)
    go.set()
    driver.join(5)
    assert not driver.is_alive()
    assert not mgr.is_held("a")
    assert adapter.calls == ["inject", "restore", "verify"]
    (rec,) = mgr.records()
    assert rec.cut_short is True
    clock.advance(40.0)
    sch.tick(clock.now)  # no stale hold-expiry release remains
    assert adapter.calls.count("restore") == 1


P = {"anchor": {"kind": "run_start"}, "hold": 2.0, "period": 10.0, "tolerance": 1}


def _run_cycle(sch, clock, seconds, step=0.5):
    for _ in range(int(seconds / step)):
        clock.advance(step)
        sch.tick(clock.now)


def test_cycle_fires_every_period_from_scheduled_time(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(tmp_path, {**P, "count": 3})
    t0 = clock.now
    sch.on_event(_ev(clock, "run_start"))
    sch.tick(clock.now)
    _run_cycle(sch, clock, 40)
    fired = [r for r in mgr.records() if r.fired]
    assert [r.cycle["index"] for r in fired] == [1, 2, 3]
    assert [r.scheduled_ns - t0 for r in fired] == [0, 10_000_000_000, 20_000_000_000]
    assert adapter.calls.count("restore") == 3
    assert sch.cycles() == {
        "a": {"firings": 3, "stopped": "count_reached", "anchor_ignored_while_cycling": False}
    }


def test_late_actuation_does_not_drift_the_cycle(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(tmp_path, {**P, "count": 2})
    t0 = clock.now
    sch.on_event(_ev(clock, "run_start"))
    clock.advance(0.7)  # the first firing runs 0.7 s late
    sch.tick(clock.now)
    _run_cycle(sch, clock, 20)
    second = [r for r in mgr.records() if r.fired][1]
    assert second.scheduled_ns - t0 == 10_000_000_000


def test_failed_restore_stops_the_cycle(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(tmp_path, P)
    sch.on_event(_ev(clock, "run_start"))
    sch.tick(clock.now)
    adapter.fail_restore = True
    with pytest.raises(ImpairmentError):
        _run_cycle(sch, clock, 3)
    adapter.fail_restore = False
    _run_cycle(sch, clock, 30)
    assert adapter.calls.count("inject") == 1
    assert sch.cycles()["a"]["stopped"] == "action_failed"


def test_failed_inject_stops_the_cycle(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(tmp_path, P)
    sch.on_event(_ev(clock, "run_start"))
    sch.tick(clock.now)
    _run_cycle(sch, clock, 3)
    adapter.fail_inject = True
    with pytest.raises(ImpairmentError):
        _run_cycle(sch, clock, 10)
    adapter.fail_inject = False
    _run_cycle(sch, clock, 30)
    assert adapter.calls.count("inject") == 1 and adapter.calls.count("inject!") == 1
    assert sch.cycles()["a"]["stopped"] == "action_failed"


def test_gap_overrun_is_recorded_and_warned(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(tmp_path, {**P, "count": 2})
    adapter.restore_s = 9.0  # restore at +2 s ends at +11 s, past the +10 s slot
    sch.on_event(_ev(clock, "run_start"))
    sch.tick(clock.now)
    _run_cycle(sch, clock, 25)
    second = [r for r in mgr.records() if r.fired][1]
    assert second.cycle["gap_overrun"] is True
    # verify ended at +11.0 s, firing 2 started on the +11.5 s tick: positive, not the overrun
    assert second.cycle["gap_s"] == pytest.approx(0.5)
    assert (
        "impairment a (cycle_gap_overrun): the gap before firing 2 was 0.5 s, not the "
        "declared 8 s: restore and verify ran past the next firing's slot"
    ) in mgr.warning_lines()


def test_rematch_while_cycling_is_ignored_and_recorded(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "epoch"}, "hold": 2.0, "period": 10.0, "tolerance": 1}
    )
    for epoch in (1, 2, 3):
        sch.on_event(_ev(clock, "progress", epoch=epoch))
        sch.tick(clock.now)
        clock.advance(0.5)
        sch.tick(clock.now)
    assert adapter.calls.count("inject") == 1
    assert sch.cycles()["a"]["anchor_ignored_while_cycling"] is True


def test_scope_end_drops_pending_repeats_quietly(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "trial_start"}, "hold": 2.0, "period": 10.0, "tolerance": 1}
    )
    sch.on_event(_ev(clock, "trial_start"))
    sch.tick(clock.now)
    _run_cycle(sch, clock, 5)  # first firing done, second pending at +10 s
    sch.on_event(_ev(clock, "trial_end"))
    sch.tick(clock.now)
    sch.finish()
    assert [r.fired for r in mgr.records()] == [True]  # no "not fired" record for the repeat
    assert sch.cycles()["a"]["stopped"] == "scope_ended"


def test_cycle_running_at_run_end_reports_scope_ended(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(tmp_path, P)
    sch.on_event(_ev(clock, "run_start"))
    sch.tick(clock.now)
    _run_cycle(sch, clock, 15)
    sch.finish()
    assert sch.cycles()["a"]["stopped"] == "scope_ended"


def test_run_anchored_cycle_outlives_a_trial(tmp_path):
    """A repeat queued during a trial keeps the run_start anchor's scope, not the trial's."""
    sch, mgr, adapter, clock = setup_scheduler(tmp_path, {**P, "count": 3})
    sch.on_event(_ev(clock, "run_start"))
    sch.tick(clock.now)
    clock.advance(1.0)
    sch.on_event(_ev(clock, "trial_start"))
    _run_cycle(sch, clock, 14)  # firing 2 at +10 s runs inside the trial, queues firing 3
    sch.on_event(_ev(clock, "trial_end"))
    sch.tick(clock.now)
    _run_cycle(sch, clock, 10)
    assert [r.cycle["index"] for r in mgr.records() if r.fired] == [1, 2, 3]
    assert sch.cycles()["a"]["stopped"] == "count_reached"


def test_trial_ending_during_a_cycle_inject_stops_the_cycle(tmp_path):
    """The trial ends while a repeat's inject is in flight: released at once, nothing queued."""
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "trial_start"}, "hold": 2.0, "period": 10.0, "tolerance": 1}
    )
    real_inject = adapter.inject

    def inject_while_trial_ends():
        done = real_inject()
        if adapter.calls.count("inject") == 2:
            sch.on_event(_ev(clock, "trial_end"))  # lands mid-fire(), as on_event can
        return done

    adapter.inject = inject_while_trial_ends
    sch.on_event(_ev(clock, "trial_start"))
    sch.tick(clock.now)
    _run_cycle(sch, clock, 10)  # firing 2 at +10 s; its trial ends during the inject
    assert not mgr.is_held("a")
    assert sch.next_due_ns() is None
    assert sch.cycles()["a"] == {
        "firings": 2,
        "stopped": "scope_ended",
        "anchor_ignored_while_cycling": False,
    }


T = {"anchor": {"kind": "trial_start"}, "hold": 2.0, "period": 10.0, "tolerance": 1}


def _trial(sch, clock, seconds):
    sch.on_event(_ev(clock, "trial_start"))
    sch.tick(clock.now)
    _run_cycle(sch, clock, seconds)
    sch.on_event(_ev(clock, "trial_end"))
    sch.tick(clock.now)


def test_trial_anchored_cycle_runs_again_in_each_trial(tmp_path):
    """One cycle per anchor scope: every repetition is impaired, each from index 1."""
    sch, mgr, adapter, clock = setup_scheduler(tmp_path, T)
    _trial(sch, clock, 15)  # firings at +0 and +10 s
    _trial(sch, clock, 15)
    sch.finish()
    assert [r.cycle["index"] for r in mgr.records() if r.fired] == [1, 2, 1, 2]
    assert sch.cycles() == {
        "a": {"firings": 4, "stopped": "scope_ended", "anchor_ignored_while_cycling": False}
    }


def test_match_after_count_reached_in_the_same_scope_is_recorded_and_warned(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path,
        {
            "anchor": {"kind": "epoch", "match": {"epoch": 1}},
            "hold": 2.0,
            "period": 10.0,
            "count": 1,
            "tolerance": 1,
        },
    )
    # A plugin run is one scope; a workload restarts its epochs in each repetition,
    # so epoch 1 comes round again in repetition 2.
    for iteration, epoch in ((1, 1), (1, 2), (2, 1)):
        sch.on_event(_ev(clock, "progress", iteration=iteration, epoch=epoch))
        sch.tick(clock.now)
        _run_cycle(sch, clock, 3)
    sch.finish()
    assert adapter.calls.count("inject") == 1
    records = mgr.records()
    assert [(r.fired, r.skipped_after_cycle) for r in records] == [
        (True, None),
        (False, "count_reached"),
    ]
    assert records[1].anchor["levels"] == {"iteration": 2, "epoch": 1}
    assert sch.cycles() == {
        "a": {"firings": 1, "stopped": "count_reached", "anchor_ignored_while_cycling": False}
    }
    assert mgr.warning_lines() == [
        "impairment a matched its anchor again after its cycle stopped (count_reached): "
        "a periodic trigger runs one cycle per scope, so this match did not fire"
    ]


def test_match_after_a_failed_cycle_stays_unrecorded(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path,
        {
            "anchor": {"kind": "epoch", "match": {"epoch": 1}},
            "hold": 2.0,
            "period": 10.0,
            "tolerance": 1,
        },
    )
    adapter.fail_inject = True
    sch.on_event(_ev(clock, "progress", iteration=1, epoch=1))
    with pytest.raises(ImpairmentError):
        sch.tick(clock.now)
    adapter.fail_inject = False
    for iteration, epoch in ((1, 2), (2, 1)):
        sch.on_event(_ev(clock, "progress", iteration=iteration, epoch=epoch))
        sch.tick(clock.now)
    assert sch.cycles()["a"]["stopped"] == "action_failed"
    assert adapter.calls.count("inject!") == 1 and "inject" not in adapter.calls
    assert not any(r.skipped_after_cycle for r in mgr.records())


def test_count_reached_cycle_runs_again_in_the_next_trial(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(tmp_path, {**T, "count": 1})
    _trial(sch, clock, 15)
    _trial(sch, clock, 15)
    assert [r.cycle["index"] for r in mgr.records() if r.fired] == [1, 1]
    assert sch.cycles()["a"] == {
        "firings": 2,
        "stopped": "count_reached",
        "anchor_ignored_while_cycling": False,
    }


def test_failed_action_stops_cycling_for_the_rest_of_the_run(tmp_path):
    sch, mgr, adapter, clock = setup_scheduler(tmp_path, T)
    sch.on_event(_ev(clock, "trial_start"))
    sch.tick(clock.now)
    adapter.fail_restore = True
    with pytest.raises(ImpairmentError):
        _run_cycle(sch, clock, 3)
    adapter.fail_restore = False
    sch.on_event(_ev(clock, "trial_end"))
    sch.tick(clock.now)
    _trial(sch, clock, 15)
    sch.finish()
    assert adapter.calls.count("inject") == 1
    assert len(mgr.records()) == 1
    assert sch.cycles()["a"]["stopped"] == "action_failed"


def test_periodic_declaration_whose_anchor_never_arrived_still_has_a_summary(tmp_path):
    """Each periodic declaration gets a cycle summary, matched or not
    (docs/site/contributing/design/impairments.md#records)."""
    sch, mgr, adapter, clock = setup_scheduler(
        tmp_path, {"anchor": {"kind": "trial_start"}, "hold": 2.0, "period": 10.0, "tolerance": 1}
    )
    sch.on_event(_ev(clock, "run_start"))
    assert sch.cycles() == {
        "a": {"firings": 0, "stopped": None, "anchor_ignored_while_cycling": False}
    }
    sch.finish()
    assert sch.cycles() == {
        "a": {"firings": 0, "stopped": "scope_ended", "anchor_ignored_while_cycling": False}
    }
    assert [r.fired for r in mgr.records()] == [False]  # still recorded as not fired
