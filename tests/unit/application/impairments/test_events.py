import pytest

from fabricgym._application.impairments.events import RunEvent, RunEventStream
from fabricgym.workloads import ProgressEvent
from tests.impairment_fakes import FakeClock

pytestmark = pytest.mark.unit


def test_lifecycle_and_progress_events():
    clock = FakeClock()
    stream = RunEventStream(clock)
    seen: list[RunEvent] = []
    stream.subscribe(seen.append)
    stream.publish_lifecycle("run_start")
    stream.publish_lifecycle("trial_start", trial=2)
    stream.publish_progress(ProgressEvent.of(("size", 3, 5), ("iteration", 7, 20)))
    assert seen == [
        RunEvent("run_start", {}, clock.now),
        RunEvent("trial_start", {"trial": 2}, clock.now),
        RunEvent("progress", {"size": 3, "iteration": 7}, clock.now),
    ]


def test_tee_forwards_to_both():
    stream = RunEventStream(FakeClock())
    got: list[RunEvent] = []
    stream.subscribe(got.append)
    downstream: list[ProgressEvent] = []
    progress = stream.tee(downstream.append)
    ev = ProgressEvent.of(("iteration", 1, 3))
    progress(ev)
    assert downstream == [ev] and got[0].levels == {"iteration": 1}


def test_subscriber_exception_does_not_reach_publisher():
    stream = RunEventStream(FakeClock())

    def boom(_e):
        raise RuntimeError("x")

    stream.subscribe(boom)
    stream.publish_lifecycle("run_start")  # must not raise
