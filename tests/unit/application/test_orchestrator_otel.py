from typing import Any
from unittest.mock import Mock

import pytest

from fabricgym._application.exceptions import TelemetryError
from fabricgym._application.orchestrator import ResultsRepository, RunOrchestrator
from fabricgym._domain.otel import OtelReport
from fabricgym._domain.results import WorkloadMetrics
from fabricgym._domain.run import Run, RunStatus

pytestmark = pytest.mark.unit


class FakeOtel:
    def __init__(self, stop_raises: Exception | None = None, experiment: Run | None = None):
        self.events: list[str] = []
        self.stop_raises = stop_raises
        self.experiment = experiment
        self.seen_at_stop: tuple[Any, Any] | None = None

    def start(self) -> None:
        self.events.append("start")

    def stop(self) -> OtelReport:
        self.events.append("stop")
        if self.experiment is not None:
            self.seen_at_stop = (self.experiment.completed_at, self.experiment.status)
        if self.stop_raises:
            raise self.stop_raises
        return OtelReport(manifest_block={"status": "ok"}, warnings=("sink lag",))

    def abort(self) -> None:
        self.events.append("abort")


def _experiment(minimal_topology: Any, traffic_workload: Any) -> Run:
    return Run(
        name="trial-a",
        topology=minimal_topology,
        workload=traffic_workload,
    )


def _runner(events: list[str], side_effect: BaseException | None = None) -> Mock:
    runner = Mock()

    def run(*_a: Any) -> WorkloadMetrics:
        events.append("run")
        if side_effect:
            raise side_effect
        return WorkloadMetrics(jct_seconds=1.0, throughput_gbps=1.0)

    runner.run.side_effect = run
    return runner


def test_start_run_stop_order_and_manifest(
    minimal_topology: Any, traffic_workload: Any, tmp_path: Any
) -> None:
    otel = FakeOtel()
    storage = Mock(spec=ResultsRepository)
    storage.save.return_value = tmp_path
    orch = RunOrchestrator(workload_runner=_runner(otel.events), storage=storage, otel=otel)
    results = orch.execute(_experiment(minimal_topology, traffic_workload))
    assert otel.events == ["start", "run", "stop"]
    assert results.telemetry_otel == {"status": "ok"}
    assert results.warnings == ["sink lag"]
    assert results.tags["telemetry_sources"] == "otlp"  # the collector runs on every run
    saved = storage.save.call_args.args[0]
    assert saved.telemetry_otel == {"status": "ok"}


def test_stop_runs_after_run_window_is_closed(minimal_topology: Any, traffic_workload: Any) -> None:
    """Collector shutdown must not inflate end_time/duration (ruling R2)."""
    experiment = _experiment(minimal_topology, traffic_workload)
    otel = FakeOtel(experiment=experiment)
    RunOrchestrator(workload_runner=_runner(otel.events), otel=otel).execute(experiment)
    assert otel.seen_at_stop is not None
    completed_at, status = otel.seen_at_stop
    assert completed_at is not None
    assert status == RunStatus.COMPLETED


def test_workload_failure_aborts_and_reraises(minimal_topology: Any, traffic_workload: Any) -> None:
    otel = FakeOtel()
    orch = RunOrchestrator(
        workload_runner=_runner(otel.events, RuntimeError("rank died")), otel=otel
    )
    with pytest.raises(RuntimeError, match="rank died"):
        orch.execute(_experiment(minimal_topology, traffic_workload))
    assert otel.events == ["start", "run", "abort"]


def test_keyboard_interrupt_aborts_collector_and_reraises(
    minimal_topology: Any, traffic_workload: Any
) -> None:
    otel = FakeOtel()
    orch = RunOrchestrator(workload_runner=_runner(otel.events, KeyboardInterrupt()), otel=otel)
    with pytest.raises(KeyboardInterrupt):
        orch.execute(_experiment(minimal_topology, traffic_workload))
    assert otel.events == ["start", "run", "abort"]


def test_durable_loss_fails_the_run_without_saving(
    minimal_topology: Any, traffic_workload: Any
) -> None:
    otel = FakeOtel(stop_raises=TelemetryError("lost data"))
    storage = Mock(spec=ResultsRepository)
    orch = RunOrchestrator(workload_runner=_runner(otel.events), storage=storage, otel=otel)
    experiment = _experiment(minimal_topology, traffic_workload)
    with pytest.raises(TelemetryError, match="lost data"):
        orch.execute(experiment)
    storage.save.assert_not_called()
    assert experiment.status == RunStatus.FAILED
    # stop() tears down after its own failure; the orchestrator adds nothing.
    assert otel.events == ["start", "run", "stop"]


# -- the window between start() returning and stop() (no leaked collector) ----


def test_progress_broker_failure_after_start_aborts_and_reraises(
    minimal_topology: Any, traffic_workload: Any
) -> None:
    otel = FakeOtel()
    broker = Mock()
    broker.mark_run_start.side_effect = RuntimeError("broker down")
    orch = RunOrchestrator(workload_runner=_runner(otel.events), otel=otel, progress_broker=broker)
    with pytest.raises(RuntimeError, match="broker down"):
        orch.execute(_experiment(minimal_topology, traffic_workload))
    assert otel.events == ["start", "abort"]


def test_unexpected_workload_output_aborts_and_reraises(
    minimal_topology: Any, traffic_workload: Any
) -> None:
    otel = FakeOtel()
    runner = Mock()
    runner.run.side_effect = lambda *_a: otel.events.append("run")  # returns None
    orch = RunOrchestrator(workload_runner=runner, otel=otel)
    with pytest.raises(AttributeError, match="jct_seconds"):
        orch.execute(_experiment(minimal_topology, traffic_workload))
    assert otel.events == ["start", "run", "abort"]


def test_interrupt_as_the_workload_returns_aborts_and_reraises(
    minimal_topology: Any, traffic_workload: Any
) -> None:
    otel = FakeOtel()
    broker = Mock()
    broker.mark_run_end.side_effect = KeyboardInterrupt()
    orch = RunOrchestrator(workload_runner=_runner(otel.events), otel=otel, progress_broker=broker)
    with pytest.raises(KeyboardInterrupt):
        orch.execute(_experiment(minimal_topology, traffic_workload))
    assert otel.events == ["start", "run", "abort"]


def test_no_otel_is_unchanged(minimal_topology: Any, traffic_workload: Any) -> None:
    events: list[str] = []
    results = RunOrchestrator(workload_runner=_runner(events)).execute(
        _experiment(minimal_topology, traffic_workload)
    )
    assert results.telemetry_otel is None and results.warnings == []
    assert "telemetry_sources" not in results.tags  # no source ran
