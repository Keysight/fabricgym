"""A run passes telemetry only when every expected (source, node) and
(source, workload) recorded data (the telemetry expectations design, §4)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from fabricgym._application import telemetry_gate
from fabricgym._application.exceptions import TelemetryError
from fabricgym._application.orchestrator import ResultsRepository, RunOrchestrator
from fabricgym._domain.otel import OtelReport
from fabricgym._domain.results import WorkloadMetrics
from fabricgym._domain.run import Run, RunStatus
from fabricgym._domain.telemetry import TelemetryConfig
from fabricgym._domain.telemetry_expectations import TelemetryRefused
from tests.unit.application.telemetry_fakes import FakeManager, FakeSource, topology_with

pytestmark = pytest.mark.unit

OTLP_METRICS = {"status": "ok", "signals": {"metrics": {"accepted": 12}}}
OTLP_NOTHING = {"status": "ok", "signals": {"metrics": {"accepted": 0}}}


@pytest.fixture(autouse=True)
def _fast_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(telemetry_gate, "FRESHNESS_TIMEOUT_S", 0.0)
    monkeypatch.setattr(telemetry_gate, "POLL_INTERVAL_S", 0.0)


@pytest.fixture
def declare_workload(monkeypatch: pytest.MonkeyPatch):
    """Make the run's workload declare these workload-scope sources."""
    from fabricgym._domain.workloads.registry import WorkloadDefinition, default_registry

    def declare(*sources: str) -> None:
        definition = WorkloadDefinition(
            vendor="acme",
            name="gen",
            description="a workload declaring telemetry",
            provides=[],
            params=[],
            runner_factory=lambda ctx: None,  # type: ignore[arg-type,return-value]
            telemetry=list(sources),
        )
        monkeypatch.setattr(default_registry, "get", lambda kind: definition)

    declare()
    return declare


class FakeOtel:
    def __init__(self, block: dict[str, Any], stop_raises: Exception | None = None) -> None:
        self.block = block
        self.stop_raises = stop_raises
        self.events: list[str] = []

    def start(self) -> None:
        self.events.append("start")

    def stop(self) -> OtelReport:
        self.events.append("stop")
        if self.stop_raises is not None:
            raise self.stop_raises
        return OtelReport(manifest_block=self.block)

    def abort(self) -> None:
        self.events.append("abort")


class RecordingExporter:
    """Stands in for TimeseriesExporter; records the catalog it was asked for."""

    instances: list[RecordingExporter] = []

    def __init__(self, **_: Any) -> None:
        self.metrics: list[str] | None = None
        RecordingExporter.instances.append(self)

    def export_experiment(self, *, run_path: Path, output_path: Path, metrics: list[str]):
        from fabricgym._infrastructure.telemetry import ExportResult

        self.metrics = metrics
        output_path.write_bytes(b"")
        return ExportResult(
            output_path=output_path,
            rows_exported=1,
            metrics_exported=len(metrics),
            file_size_bytes=0,
            duration_seconds=0.0,
        )


@pytest.fixture
def exporter(monkeypatch: pytest.MonkeyPatch) -> type[RecordingExporter]:
    RecordingExporter.instances = []
    monkeypatch.setattr("fabricgym._infrastructure.telemetry.TimeseriesExporter", RecordingExporter)
    return RecordingExporter


def _storage(run_dir: Path) -> Mock:
    def save(results: Any) -> Path:
        results.save_to_directory(run_dir)
        return run_dir

    storage = Mock(spec=ResultsRepository)
    storage.save.side_effect = save
    return storage


def _runner(events: list[Any] | None = None, error: BaseException | None = None) -> Mock:
    runner = Mock()

    def run(*_: Any) -> WorkloadMetrics:
        if events is not None:
            events.append("workload")
        if error is not None:
            raise error
        return WorkloadMetrics(jct_seconds=1.0, throughput_gbps=1.0)

    runner.run.side_effect = run
    return runner


def _run(declarations: dict[str, list[str] | None], traffic_workload: Any, *, enabled=True) -> Run:
    return Run(
        name="t",
        topology=topology_with(declarations),
        workload=traffic_workload,
        telemetry=TelemetryConfig(enabled=True) if enabled else None,
    )


def _manifest(run_dir: Path) -> dict[str, Any]:
    manifest: dict[str, Any] = json.loads((run_dir / "manifest.json").read_text())
    return manifest


# --- refused before anything starts -------------------------------------------


def test_an_api_run_with_nothing_expected_is_refused_before_any_source_starts(
    traffic_workload, declare_workload
):
    manager = FakeManager(FakeSource("gnmi"))
    runner = _runner()
    with pytest.raises(TelemetryRefused, match="Nothing would be recorded"):
        RunOrchestrator(workload_runner=runner, telemetry=manager).execute(
            _run({"s1": []}, traffic_workload)
        )
    assert manager.events == []
    runner.run.assert_not_called()


def test_an_api_run_on_a_topology_built_before_declarations_is_refused(
    traffic_workload, declare_workload
):
    manager = FakeManager(FakeSource("gnmi"))
    with pytest.raises(
        TelemetryRefused, match=r"rebuild and redeploy it \(`fabric build`, then `fabric deploy`\)"
    ):
        RunOrchestrator(workload_runner=_runner(), telemetry=manager).execute(
            _run({"s1": None}, traffic_workload)
        )
    assert manager.events == []


def test_a_workload_expectation_without_a_collector_is_refused(traffic_workload, declare_workload):
    declare_workload("otlp")
    with pytest.raises(TelemetryRefused, match="otlp"):
        RunOrchestrator(workload_runner=_runner(), telemetry=FakeManager()).execute(
            _run({"s1": []}, traffic_workload)
        )


# --- before the workload ------------------------------------------------------


def test_each_source_starts_with_exactly_the_nodes_that_expect_it(
    traffic_workload, declare_workload, exporter, tmp_path
):
    gnmi, netdev = FakeSource("gnmi"), FakeSource("netdev")
    RunOrchestrator(
        workload_runner=_runner(),
        telemetry=FakeManager(gnmi, netdev),
        storage=_storage(tmp_path),
    ).execute(_run({"s1": ["gnmi"], "s2": ["gnmi", "netdev"], "l1": ["netdev"]}, traffic_workload))
    assert gnmi.started_with == ["s1", "s2"]
    assert netdev.started_with == ["l1", "s2"]


def test_the_credential_store_reaches_the_sources(
    traffic_workload, declare_workload, exporter, tmp_path
):
    """Nodes whose gnmi block requires mTLS need the store to start collection."""
    store = object()
    manager = FakeManager(FakeSource("gnmi"))
    RunOrchestrator(
        workload_runner=_runner(),
        telemetry=manager,
        storage=_storage(tmp_path),
        credential_store=store,  # type: ignore[arg-type]
    ).execute(_run({"s1": ["gnmi"]}, traffic_workload))
    assert manager.credential_store is store


def test_stale_node_fails_before_workload_naming_it(traffic_workload, declare_workload):
    gnmi = FakeSource("gnmi", fresh={"s1"})
    manager = FakeManager(gnmi)
    runner = _runner()
    run = _run({"s1": ["gnmi"], "s2": ["gnmi"]}, traffic_workload)
    with pytest.raises(TelemetryError) as exc_info:
        RunOrchestrator(workload_runner=runner, telemetry=manager).execute(run)
    message = str(exc_info.value)
    assert "gnmi: s2" in message
    assert "gnmi diagnosis: s2\n" in message + "\n"  # diagnosed for the stale node only
    assert "s1" not in message
    runner.run.assert_not_called()
    assert run.status == RunStatus.FAILED


def test_a_source_that_cannot_start_fails_before_the_workload(traffic_workload, declare_workload):
    gnmi = FakeSource("gnmi", start_error=RuntimeError("could not resolve OID"))
    runner = _runner()
    with pytest.raises(TelemetryError, match="gnmi.*could not resolve OID"):
        RunOrchestrator(workload_runner=runner, telemetry=FakeManager(gnmi)).execute(
            _run({"s1": ["gnmi"]}, traffic_workload)
        )
    runner.run.assert_not_called()


def test_a_telemetry_error_from_start_reaches_the_user_unwrapped(
    traffic_workload, declare_workload
):
    """It already says what is wrong and how to fix it (a scrape job not loaded)."""
    error = TelemetryError("restart the stack")
    gnmi = FakeSource("gnmi", start_error=error)
    with pytest.raises(TelemetryError) as exc_info:
        RunOrchestrator(workload_runner=_runner(), telemetry=FakeManager(gnmi)).execute(
            _run({"s1": ["gnmi"]}, traffic_workload)
        )
    assert exc_info.value is error


def test_the_run_window_opens_only_after_every_node_is_fresh(
    traffic_workload, declare_workload, exporter, tmp_path
):
    manager = FakeManager(FakeSource("gnmi"))
    runner = _runner(manager.events)
    RunOrchestrator(workload_runner=runner, telemetry=manager, storage=_storage(tmp_path)).execute(
        _run({"s1": ["gnmi"]}, traffic_workload)
    )
    assert manager.events == [
        "ensure_running",
        ("start", "gnmi"),
        "workload",
        ("end_fresh", "gnmi"),
        ("stop", "gnmi"),
    ]


# --- after the workload -------------------------------------------------------


def test_node_recorded_nothing_fails_after_workload(
    traffic_workload, declare_workload, exporter, tmp_path
):
    """The run fails naming the missing pair, and still exports what the
    nodes that did record sent: that is what explains the dark one."""
    netdev = FakeSource("netdev", catalog=["fabricgym_iface_in_octets"], recorded={"l2"})
    manager = FakeManager(netdev)
    runner = _runner(manager.events)
    run = _run({"l1": ["netdev"], "l2": ["netdev"]}, traffic_workload)
    with pytest.raises(TelemetryError) as exc_info:
        RunOrchestrator(
            workload_runner=runner, telemetry=manager, storage=_storage(tmp_path)
        ).execute(run)
    message = str(exc_info.value)
    assert "(netdev, l1)" in message
    assert "(netdev, l2)" not in message
    assert "netdev diagnosis: l1" in message
    assert "workload" in manager.events  # it failed after the workload ran
    assert run.status == RunStatus.FAILED
    manifest = _manifest(tmp_path)
    assert manifest["telemetry"]["status"] == "failed"
    assert manifest["telemetry"]["recorded"] == {"netdev": ["l2"]}
    assert [e.metrics for e in exporter.instances] == [
        ["fabricgym_iface_in_octets", "fabricgym_netdev_target_up"]
    ]
    assert (tmp_path / "timeseries.parquet").exists()
    assert manifest["telemetry_export_status"] == "success"
    assert manifest["artifacts"]["timeseries_parquet"].endswith("timeseries.parquet")


def test_a_failed_verdict_whose_export_also_fails_names_the_recovery(
    traffic_workload, declare_workload, monkeypatch, tmp_path
):
    from fabricgym._infrastructure.telemetry import ExportError

    class FailingExporter:
        def __init__(self, **_: Any) -> None:
            pass

        def export_experiment(self, **_: Any):
            raise ExportError("No metrics data retrieved from Prometheus")

    monkeypatch.setattr("fabricgym._infrastructure.telemetry.TimeseriesExporter", FailingExporter)
    netdev = FakeSource("netdev", catalog=["fabricgym_iface_in_octets"], recorded={"l2"})
    with pytest.raises(TelemetryError) as exc_info:
        RunOrchestrator(
            workload_runner=_runner(), telemetry=FakeManager(netdev), storage=_storage(tmp_path)
        ).execute(_run({"l1": ["netdev"], "l2": ["netdev"]}, traffic_workload))
    message = str(exc_info.value)
    assert "(netdev, l1)" in message
    assert "No metrics data retrieved from Prometheus" in message
    assert "recover with: fabricgym telemetry export " in message
    manifest = _manifest(tmp_path)
    assert manifest["telemetry"]["status"] == "failed"
    assert manifest["telemetry_export_status"].startswith("failed:")


def test_case1_gnmi_dies_otlp_ok_fails(traffic_workload, declare_workload, exporter, tmp_path):
    """Owner decision: every source that ran must succeed, even when the
    workload's OTLP was recorded in full."""
    declare_workload("otlp")
    gnmi = FakeSource("gnmi", recorded=set())
    with pytest.raises(TelemetryError, match=r"\(gnmi, s1\)"):
        RunOrchestrator(
            workload_runner=_runner(),
            telemetry=FakeManager(gnmi),
            storage=_storage(tmp_path),
            otel=FakeOtel(OTLP_METRICS),
        ).execute(_run({"s1": ["gnmi"]}, traffic_workload))
    telemetry = _manifest(tmp_path)["telemetry"]
    assert telemetry["workload_recorded"] == {"otlp": True}
    assert telemetry["recorded"] == {"gnmi": []}


def test_a_workload_that_pushed_nothing_fails(traffic_workload, declare_workload, tmp_path):
    declare_workload("otlp")
    with pytest.raises(TelemetryError, match=r"\(otlp, workload\)"):
        RunOrchestrator(
            workload_runner=_runner(),
            telemetry=FakeManager(),
            storage=_storage(tmp_path),
            otel=FakeOtel(OTLP_NOTHING),
        ).execute(_run({"s1": []}, traffic_workload))
    assert _manifest(tmp_path)["telemetry"]["workload_recorded"] == {"otlp": False}


def test_the_collectors_durable_loss_fails_a_run_nothing_expected_of_it(
    traffic_workload, declare_workload
):
    """The always-on OTLP collector's loss fails the run whether or not the
    workload declared otlp: any source that ran and failed fails the run."""
    manager = FakeManager(FakeSource("gnmi"))
    otel = FakeOtel(OTLP_NOTHING, stop_raises=TelemetryError("durable loss: 3 batches"))
    with pytest.raises(TelemetryError, match="durable loss"):
        RunOrchestrator(workload_runner=_runner(), telemetry=manager, otel=otel).execute(
            _run({"s1": ["gnmi"]}, traffic_workload)
        )
    assert manager.events[-1] == ("stop", "gnmi")


def test_reading_what_was_recorded_failing_fails_the_run(
    traffic_workload, declare_workload, exporter, tmp_path
):
    """A read-back failure fails the run, but only after the completed
    workload's results are saved and the export is attempted: the manifest
    and the `telemetry export` recovery path must survive it."""
    gnmi = FakeSource("gnmi", catalog=["m"], recorded_error=RuntimeError("Prometheus unreachable"))
    run = _run({"s1": ["gnmi"]}, traffic_workload)
    with pytest.raises(TelemetryError, match="Prometheus unreachable"):
        RunOrchestrator(
            workload_runner=_runner(), telemetry=FakeManager(gnmi), storage=_storage(tmp_path)
        ).execute(run)
    assert run.status == RunStatus.FAILED
    telemetry = _manifest(tmp_path)["telemetry"]
    assert telemetry["status"] == "failed"
    assert "Prometheus unreachable" in telemetry["error"]
    assert telemetry["expected"] == {"nodes": {"gnmi": ["s1"]}, "workload": []}
    assert [e.metrics for e in exporter.instances] == [["gnmic_target_state", "m"]]


def test_a_read_back_failure_whose_export_also_fails_names_the_recovery(
    traffic_workload, declare_workload, monkeypatch, tmp_path
):
    from fabricgym._infrastructure.telemetry import ExportError

    class FailingExporter:
        def __init__(self, **_: Any) -> None:
            pass

        def export_experiment(self, **_: Any):
            raise ExportError("Prometheus down")

    monkeypatch.setattr("fabricgym._infrastructure.telemetry.TimeseriesExporter", FailingExporter)
    gnmi = FakeSource("gnmi", catalog=["m"], recorded_error=RuntimeError("Prometheus unreachable"))
    with pytest.raises(TelemetryError) as exc_info:
        RunOrchestrator(
            workload_runner=_runner(), telemetry=FakeManager(gnmi), storage=_storage(tmp_path)
        ).execute(_run({"s1": ["gnmi"]}, traffic_workload))
    message = str(exc_info.value)
    # The verdict's error first, the export failure and its recovery after.
    assert message.index("Prometheus unreachable") < message.index("Telemetry export failed")
    assert "recover with: fabricgym telemetry export " in message
    assert _manifest(tmp_path)["telemetry"]["status"] == "failed"


def test_a_collector_that_dies_mid_run_fails(
    traffic_workload, declare_workload, exporter, tmp_path
):
    """Owner decision: a gNMI collector that dies mid-run fails the run. It
    recorded samples early in the window, so only the end-of-run freshness
    reading catches it; a node that recorded nothing is a plain miss."""
    gnmi = FakeSource("gnmi", catalog=["m"], recorded={"s1", "s2"}, end_fresh={"s2"})
    run = _run({"s1": ["gnmi"], "s2": ["gnmi"], "s3": ["gnmi"]}, traffic_workload)
    with pytest.raises(TelemetryError) as exc_info:
        RunOrchestrator(
            workload_runner=_runner(), telemetry=FakeManager(gnmi), storage=_storage(tmp_path)
        ).execute(run)
    message = str(exc_info.value)
    assert "expected and not recorded during the run: (gnmi, s3)." in message
    assert "collection stopped mid-run" in message
    assert "stopped mid-run" in message and "(gnmi, s1)" in message
    assert "(gnmi, s2)" not in message
    assert "gnmi diagnosis: s1, s3" in message
    telemetry = _manifest(tmp_path)["telemetry"]
    assert telemetry["status"] == "failed"
    assert telemetry["recorded"] == {"gnmi": ["s1", "s2"]}
    assert telemetry["stopped_mid_run"] == {"gnmi": ["s1"]}
    assert (tmp_path / "timeseries.parquet").exists()  # what was recorded is exported


def test_a_collector_that_restarted_and_recovered_passes(
    traffic_workload, declare_workload, exporter, tmp_path
):
    """A collector restarted mid-run that is fresh again by the end of the run
    passes: the end-of-run reading asks for a sample within the freshness
    budget, not for an unbroken stream."""
    gnmi = FakeSource("gnmi", catalog=["m"], end_fresh={"s1"})
    result = RunOrchestrator(
        workload_runner=_runner(), telemetry=FakeManager(gnmi), storage=_storage(tmp_path)
    ).execute(_run({"s1": ["gnmi"]}, traffic_workload))
    assert result.telemetry is not None
    assert result.telemetry["status"] == "ok"
    assert "stopped_mid_run" not in result.telemetry


def test_the_end_of_run_reading_is_taken_as_the_window_closes(
    traffic_workload, declare_workload, exporter, tmp_path
):
    """Before the OTLP collector's stop, which can take tens of seconds: a
    reading after it could age a healthy node past its freshness budget."""
    manager = FakeManager(FakeSource("gnmi", catalog=["m"]))
    otel = FakeOtel(OTLP_METRICS)
    otel.events = manager.events
    RunOrchestrator(
        workload_runner=_runner(manager.events),
        telemetry=manager,
        storage=_storage(tmp_path),
        otel=otel,
    ).execute(_run({"s1": ["gnmi"]}, traffic_workload))
    assert manager.events.index("workload") < manager.events.index(("end_fresh", "gnmi"))
    assert manager.events.index(("end_fresh", "gnmi")) < manager.events.index("stop")


def test_the_end_of_run_reading_failing_fails_the_run_after_saving(
    traffic_workload, declare_workload, exporter, tmp_path
):
    """An unreadable Prometheus at the end-of-run reading is a read-back
    failure, not a set of stopped collectors: saved, exported, then raised."""
    gnmi = FakeSource("gnmi", catalog=["m"], end_fresh_error=RuntimeError("Prometheus unreachable"))
    with pytest.raises(TelemetryError, match="Prometheus unreachable"):
        RunOrchestrator(
            workload_runner=_runner(), telemetry=FakeManager(gnmi), storage=_storage(tmp_path)
        ).execute(_run({"s1": ["gnmi"]}, traffic_workload))
    telemetry = _manifest(tmp_path)["telemetry"]
    assert telemetry["status"] == "failed"
    assert "Prometheus unreachable" in telemetry["error"]
    assert "stopped_mid_run" not in telemetry
    assert telemetry["recorded"] == {"gnmi": ["s1"]}
    assert len(exporter.instances) == 1


def test_a_passing_run_records_the_whole_block(
    traffic_workload, declare_workload, exporter, tmp_path
):
    declare_workload("otlp")
    result = RunOrchestrator(
        workload_runner=_runner(),
        telemetry=FakeManager(FakeSource("gnmi", catalog=["m"])),
        storage=_storage(tmp_path),
        otel=FakeOtel(OTLP_METRICS),
    ).execute(_run({"s1": ["gnmi"], "h": []}, traffic_workload))
    expected = {
        "status": "ok",
        "expected": {"nodes": {"gnmi": ["s1"]}, "workload": ["otlp"]},
        "recorded": {"gnmi": ["s1"]},
        "workload_recorded": {"otlp": True},
    }
    assert result.telemetry == expected
    assert _manifest(tmp_path)["telemetry"] == expected
    assert result.tags["telemetry_sources"] == "gnmi,otlp"


# --- export -------------------------------------------------------------------


def test_otlp_only_run_writes_no_parquet_and_passes(
    traffic_workload, declare_workload, exporter, tmp_path
):
    declare_workload("otlp")
    manager = FakeManager()
    result = RunOrchestrator(
        workload_runner=_runner(),
        telemetry=manager,
        storage=_storage(tmp_path),
        otel=FakeOtel(OTLP_METRICS),
    ).execute(_run({"h1": []}, traffic_workload))
    assert result.telemetry_export_status == "none"
    assert _manifest(tmp_path)["telemetry_export_status"] == "none"
    assert exporter.instances == []
    assert not (tmp_path / "timeseries.parquet").exists()
    assert "timeseries_parquet" not in result.artifacts
    assert "ensure_running" not in manager.events  # no Prometheus catalog, no stack needed


def test_export_queries_union_of_started_catalogs_and_target_gauges(
    traffic_workload, declare_workload, exporter, tmp_path
):
    manager = FakeManager(
        FakeSource("gnmi", catalog=["a", "b"]), FakeSource("netdev", catalog=["b", "c"])
    )
    result = RunOrchestrator(
        workload_runner=_runner(), telemetry=manager, storage=_storage(tmp_path)
    ).execute(_run({"s1": ["gnmi"], "l1": ["netdev"]}, traffic_workload))
    assert [e.metrics for e in exporter.instances] == [
        ["a", "b", "c", "fabricgym_netdev_target_up", "gnmic_target_state"]
    ]
    assert result.telemetry_export_status == "success"


# --- stop ---------------------------------------------------------------------


def test_every_started_source_is_stopped_on_failure(traffic_workload, declare_workload):
    """Including one whose start raised part way: its collector may be up."""
    gnmi = FakeSource("gnmi")
    netdev = FakeSource("netdev", start_error=RuntimeError("image missing"))
    manager = FakeManager(gnmi, netdev)
    with pytest.raises(TelemetryError):
        RunOrchestrator(workload_runner=_runner(), telemetry=manager).execute(
            _run({"s1": ["gnmi"], "l1": ["netdev"]}, traffic_workload)
        )
    stops = [e for e in manager.events if isinstance(e, tuple) and e[0] == "stop"]
    assert sorted(stops) == [("stop", "gnmi"), ("stop", "netdev")]


@pytest.mark.parametrize("error", [RuntimeError("boom"), KeyboardInterrupt()])
def test_every_started_source_is_stopped_when_the_workload_fails(
    traffic_workload, declare_workload, error
):
    manager = FakeManager(FakeSource("gnmi"), FakeSource("netdev"))
    with pytest.raises(type(error)):
        RunOrchestrator(workload_runner=_runner(error=error), telemetry=manager).execute(
            _run({"s1": ["gnmi"], "l1": ["netdev"]}, traffic_workload)
        )
    assert manager.events[-2:] == [("stop", "gnmi"), ("stop", "netdev")]


def test_a_failed_stop_neither_fails_a_run_nor_hides_its_error(
    traffic_workload, declare_workload, exporter, tmp_path
):
    gnmi = FakeSource("gnmi")

    def fail() -> None:
        raise TelemetryError("docker rm failed")

    gnmi.stop = fail  # type: ignore[method-assign]
    run = _run({"s1": ["gnmi"]}, traffic_workload)
    result = RunOrchestrator(
        workload_runner=_runner(), telemetry=FakeManager(gnmi), storage=_storage(tmp_path)
    ).execute(run)
    assert result.telemetry["status"] == "ok"

    with pytest.raises(RuntimeError, match="boom"):
        RunOrchestrator(
            workload_runner=_runner(error=RuntimeError("boom")), telemetry=FakeManager(gnmi)
        ).execute(_run({"s1": ["gnmi"]}, traffic_workload))


def test_an_attached_manager_is_never_deactivated(
    traffic_workload, declare_workload, exporter, tmp_path
):
    """Its gated collector is stopped by the session's teardown, never by a run."""
    manager = FakeManager(FakeSource("gnmi"))
    manager.deactivate = Mock()  # type: ignore[attr-defined]
    RunOrchestrator(
        workload_runner=_runner(), telemetry=manager, storage=_storage(tmp_path)
    ).execute(_run({"s1": ["gnmi"]}, traffic_workload))
    manager.deactivate.assert_not_called()  # type: ignore[attr-defined]


# --- telemetry off ------------------------------------------------------------


def test_telemetry_disabled_records_disabled(traffic_workload, declare_workload, tmp_path):
    manager = FakeManager(FakeSource("gnmi"))
    # Built before declarations: computing expectations would refuse it.
    result = RunOrchestrator(
        workload_runner=_runner(), telemetry=manager, storage=_storage(tmp_path)
    ).execute(_run({"s1": None}, traffic_workload, enabled=False))
    assert result.telemetry == {"status": "disabled"}
    assert _manifest(tmp_path)["telemetry"] == {"status": "disabled"}
    assert manager.events == []
    assert result.telemetry_export_status is None
