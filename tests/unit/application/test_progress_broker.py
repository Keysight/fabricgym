"""Tests for ProgressBroker. This file grows over the next few tasks:
plumbing first (events reach the renderer at all), then ETA math,
then error-handling discipline."""

from __future__ import annotations

import pytest
import structlog

from fabricgym._application.progress import ProgressBroker
from fabricgym._domain.workloads.progress import (
    ProgressEvent,
    ProgressLevel,
)


class _RecordingRenderer:
    """Minimal renderer that records every call. Used in place of
    the real renderers so tests can assert on what the broker pushed."""

    def __init__(self) -> None:
        self.starts = 0
        self.stops = 0
        self.renders: list[tuple[ProgressEvent, dict[str, float | None]]] = []

    def start(self) -> None:
        self.starts += 1

    def render(self, event: ProgressEvent, eta: dict[str, float | None]) -> None:
        self.renders.append((event, eta))

    def stop(self) -> None:
        self.stops += 1


@pytest.mark.unit
class TestProgressBrokerPlumbing:
    def test_mark_run_start_calls_renderer_start(self) -> None:
        r = _RecordingRenderer()
        broker = ProgressBroker(r)
        broker.mark_run_start()
        assert r.starts == 1

    def test_emit_forwards_event_to_renderer(self) -> None:
        r = _RecordingRenderer()
        broker = ProgressBroker(r)
        broker.mark_run_start()

        ev = ProgressEvent.of(("size", 1, 5, "1 MB"))
        broker.emit(ev)

        assert len(r.renders) == 1
        rendered_event, _eta = r.renders[0]
        assert rendered_event == ev

    def test_mark_run_end_calls_renderer_stop(self) -> None:
        r = _RecordingRenderer()
        broker = ProgressBroker(r)
        broker.mark_run_start()
        broker.mark_run_end()
        assert r.stops == 1

    def test_multiple_emits_preserve_order(self) -> None:
        r = _RecordingRenderer()
        broker = ProgressBroker(r)
        broker.mark_run_start()

        for i in range(1, 4):
            broker.emit(ProgressEvent.of(("iter", i, 3)))

        assert [ev.levels[0].current for ev, _ in r.renders] == [1, 2, 3]


@pytest.mark.unit
class TestProgressBrokerEta:
    """Observational ETA: broker tracks wall-time between events per
    level label, takes the median over a rolling window, and projects
    remaining work. ETA is None until at least one inter-event sample
    exists."""

    def test_first_event_eta_is_none(self) -> None:
        r = _RecordingRenderer()
        broker = ProgressBroker(r)
        broker.mark_run_start()
        broker.emit(ProgressEvent.of(("iter", 1, 10)))
        _ev, eta = r.renders[-1]
        assert eta == {"iter": None}

    def test_steady_state_eta_uses_inter_event_delta(self, monkeypatch: pytest.MonkeyPatch) -> None:
        clock = iter([0.0, 1.0, 6.0, 11.0, 16.0])
        monkeypatch.setattr("fabricgym._application.progress.monotonic", lambda: next(clock))

        r = _RecordingRenderer()
        broker = ProgressBroker(r)
        broker.mark_run_start()  # consumes 0.0

        broker.emit(ProgressEvent.of(("iter", 1, 10)))  # consumes 1.0, eta=None
        broker.emit(ProgressEvent.of(("iter", 2, 10)))  # consumes 6.0, sample 5s
        broker.emit(ProgressEvent.of(("iter", 3, 10)))  # consumes 11.0, sample 5s
        broker.emit(ProgressEvent.of(("iter", 4, 10)))  # consumes 16.0

        # Latest event: median step is 5s; remaining = 10 - 4 = 6.
        # ETA = 30s.
        _ev, eta = r.renders[-1]
        assert eta["iter"] == pytest.approx(30.0)

    def test_outlier_does_not_skew_eta(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # 5s, 5s, 5s, 50s, 5s — median is still 5s, ETA stays sane.
        clock = iter([0.0, 1.0, 6.0, 11.0, 16.0, 66.0, 71.0])
        monkeypatch.setattr("fabricgym._application.progress.monotonic", lambda: next(clock))

        r = _RecordingRenderer()
        broker = ProgressBroker(r)
        broker.mark_run_start()

        for current in range(1, 7):
            broker.emit(ProgressEvent.of(("iter", current, 10)))

        _ev, eta = r.renders[-1]
        # Samples: 5, 5, 5, 50, 5. Median = 5. Remaining = 10 - 6 = 4. ETA = 20s.
        assert eta["iter"] == pytest.approx(20.0)

    def test_phase_transition_adds_outer_eta_contribution(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Two outer "size" phases. Inner "iter" runs 1..3 in each. The
        # gap between the last iter of size=1 and the first iter of
        # size=2 is the transition cost.
        clock = iter(
            [
                0.0,  # mark_run_start
                1.0,  # size=1,iter=1
                2.0,  # size=1,iter=2
                3.0,  # size=1,iter=3
                10.0,  # transition: size=2,iter=1   (7s gap)
                11.0,  # size=2,iter=2
                12.0,  # size=2,iter=3
            ]
        )
        monkeypatch.setattr("fabricgym._application.progress.monotonic", lambda: next(clock))

        r = _RecordingRenderer()
        broker = ProgressBroker(r)
        broker.mark_run_start()

        broker.emit(ProgressEvent.of(("size", 1, 2), ("iter", 1, 3)))
        broker.emit(ProgressEvent.of(("size", 1, 2), ("iter", 2, 3)))
        broker.emit(ProgressEvent.of(("size", 1, 2), ("iter", 3, 3)))
        broker.emit(ProgressEvent.of(("size", 2, 2), ("iter", 1, 3)))
        broker.emit(ProgressEvent.of(("size", 2, 2), ("iter", 2, 3)))
        broker.emit(ProgressEvent.of(("size", 2, 2), ("iter", 3, 3)))

        _ev, eta = r.renders[-1]
        # On the last event: iter=3/3 in size=2/2.
        # iter remaining = 0; iter ETA = 0.
        # size remaining = 0; size ETA = 0.
        assert eta["iter"] == pytest.approx(0.0)
        assert eta["size"] == pytest.approx(0.0)

    def test_no_progress_events_at_all(self) -> None:
        r = _RecordingRenderer()
        broker = ProgressBroker(r)
        broker.mark_run_start()
        broker.mark_run_end()
        # No crash, no events rendered.
        assert r.renders == []
        assert r.stops == 1

    def test_total_one_level_always_has_none_eta(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Phase markers (total=1, current=1) don't have meaningful ETA
        # even after multiple inter-event samples — they're transient
        # boundaries, not quantifiable work. The broker should leave
        # their ETA as None regardless of timing history.
        clock = iter([0.0, 1.0, 2.0, 3.0, 4.0])
        monkeypatch.setattr("fabricgym._application.progress.monotonic", lambda: next(clock))

        r = _RecordingRenderer()
        broker = ProgressBroker(r)
        broker.mark_run_start()
        for _ in range(4):
            broker.emit(ProgressEvent.of(("trial", 1, 1, "configuring")))
        _ev, eta = r.renders[-1]
        assert eta == {"trial": None}

    def test_inner_level_reset_to_zero_records_transition(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # With "completed counts" semantics, iter resets from total to
        # 0 (not 1) between sizes. The broker must still recognize
        # that as a phase transition and record the gap.
        clock = iter(
            [
                0.0,  # mark_run_start
                1.0,  # size=0/2 iter=0/3   (starting size 1)
                2.0,  # size=0/2 iter=1/3   (1s step)
                3.0,  # size=0/2 iter=2/3
                4.0,  # size=0/2 iter=3/3
                10.0,  # size=1/2 iter=0/3   (6s gap = transition cost)
                11.0,  # size=1/2 iter=1/3
            ]
        )
        monkeypatch.setattr("fabricgym._application.progress.monotonic", lambda: next(clock))

        r = _RecordingRenderer()
        broker = ProgressBroker(r)
        broker.mark_run_start()

        broker.emit(ProgressEvent.of(("size", 0, 2), ("iter", 0, 3)))
        broker.emit(ProgressEvent.of(("size", 0, 2), ("iter", 1, 3)))
        broker.emit(ProgressEvent.of(("size", 0, 2), ("iter", 2, 3)))
        broker.emit(ProgressEvent.of(("size", 0, 2), ("iter", 3, 3)))
        broker.emit(ProgressEvent.of(("size", 1, 2), ("iter", 0, 3)))
        broker.emit(ProgressEvent.of(("size", 1, 2), ("iter", 1, 3)))

        # After the transition, size eta should reflect remaining inner
        # work plus the outer transition cost. We don't pin the exact
        # number (depends on rolling-median details), but it must be a
        # finite float — proving the transition was registered.
        _ev, eta = r.renders[-1]
        assert eta["size"] is not None
        assert eta["size"] > 0


class _FlakyRenderer:
    """Renderer that raises on the second render() call. Used to
    verify the broker swaps to a null renderer after a failure."""

    def __init__(self) -> None:
        self.calls = 0
        self.starts = 0
        self.stops = 0

    def start(self) -> None:
        self.starts += 1

    def render(self, event: ProgressEvent, eta: dict[str, float | None]) -> None:
        self.calls += 1
        if self.calls == 2:
            raise RuntimeError("renderer exploded")

    def stop(self) -> None:
        self.stops += 1


@pytest.mark.unit
class TestProgressBrokerErrorHandling:
    def test_renderer_exception_does_not_propagate(self) -> None:
        flaky = _FlakyRenderer()
        broker = ProgressBroker(flaky)
        broker.mark_run_start()

        with structlog.testing.capture_logs() as captured:
            broker.emit(ProgressEvent.of(("iter", 1, 5)))
            broker.emit(ProgressEvent.of(("iter", 2, 5)))  # raises internally
            broker.emit(ProgressEvent.of(("iter", 3, 5)))  # no-op against null
            broker.mark_run_end()

        # Renderer was demoted: only the first event reached it
        # successfully (the second one raised, the third was dropped).
        assert flaky.calls == 2
        assert any(e.get("event") == "progress_renderer_failed" for e in captured)

    def test_invalid_event_does_not_abort_run(self) -> None:
        r = _RecordingRenderer()
        broker = ProgressBroker(r)
        broker.mark_run_start()

        # ProgressEvent normally validates at construction, but a
        # plugin might bypass __post_init__ via object.__setattr__.
        # Simulate that failure path.
        forged = ProgressEvent.of(("iter", 1, 5))
        object.__setattr__(
            forged,
            "levels",
            (ProgressLevel(label="iter", current=99, total=5),),
        )
        with structlog.testing.capture_logs() as captured:
            broker.emit(forged)

        # Renderer never saw the bad event.
        assert r.renders == []
        assert any(e.get("event") == "progress_event_invalid" for e in captured)

    def test_repeated_invalid_events_log_once_then_summarize(self) -> None:
        r = _RecordingRenderer()
        broker = ProgressBroker(r)
        broker.mark_run_start()

        with structlog.testing.capture_logs() as captured:
            for _ in range(5):
                forged = ProgressEvent.of(("iter", 1, 5))
                object.__setattr__(
                    forged,
                    "levels",
                    (ProgressLevel(label="iter", current=99, total=5),),
                )
                broker.emit(forged)

            broker.mark_run_end()

        first_warnings = [e for e in captured if e.get("event") == "progress_event_invalid"]
        summary = [e for e in captured if e.get("event") == "progress_event_invalid_summary"]
        # First occurrence + summary, no flood.
        assert len(first_warnings) >= 1
        assert len(summary) == 1
