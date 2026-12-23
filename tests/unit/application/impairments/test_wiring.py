"""trials.run() and the orchestrator end to end with the fake adapter (no network)."""

from __future__ import annotations

import json
import signal
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from fabricgym import trials
from fabricgym._application.exceptions import WorkloadError
from fabricgym._application.impairments.ledger import Ledger, LedgerEntry, Owner
from fabricgym._application.impairments.manager import ImpairmentError
from fabricgym._application.impairments.session import DanglingImpairments, ImpairmentSession
from fabricgym._application.orchestrator import RunOrchestrator
from fabricgym._config.fabric_paths import LabDirError
from fabricgym._domain.impairments.registry import ImpairmentRegistry, default_registry
from fabricgym._domain.impairments.spec import ImpairmentSpec
from fabricgym._domain.otel import OtelReport
from fabricgym._domain.results import WorkloadMetrics
from fabricgym._domain.run import Run
from tests.fabric_paths_helpers import pin, pinned_paths
from tests.impairment_fakes import FakeImpairment, fake_definition
from tests.unit.application.helpers import minimal_deployed

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _restore_sigterm():
    """A run that dies before close() must not leave the session's handler behind."""
    before = signal.getsignal(signal.SIGTERM)
    yield
    signal.signal(signal.SIGTERM, before)


@pytest.fixture
def lab(tmp_path, monkeypatch, _library_only_fabric_paths):
    """One configured lab; pinned on top of the conftest's library-only paths."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "lab-a" / "fabric").mkdir(parents=True)
    (tmp_path / "fabric").mkdir()
    pin(monkeypatch, pinned_paths(tmp_path / "fabric", tmp_path / "lab-a" / "fabric"))
    return tmp_path / "lab-a"


@pytest.fixture
def store(monkeypatch):
    s: dict[str, FakeImpairment] = {}
    monkeypatch.setattr(default_registry, "_defs", {})
    default_registry.register(fake_definition(adapters=s))
    monkeypatch.setattr(default_registry, "discover_plugins", lambda: None)
    return s


def _topology(name: str = "t1"):
    return minimal_deployed(name)


def _manual(name: str = "m") -> ImpairmentSpec:
    return ImpairmentSpec(name=name, kind="fake", target={"id": name})


def _dangle(lab: Path) -> None:
    Ledger(lab / "fabric", "t1").add(
        LedgerEntry("old", "tests.fake", {"target": {"id": "old"}}, 1, Owner("other", 1, "x", "r0"))
    )


# --- trials.run() ---


def test_manual_impairment_from_trial(lab, store):
    seen: dict[str, Any] = {}

    def trial(ctx):
        ctx.impairments["m"].inject()
        # storage=None still ledgers (Review Focus 4): the entry exists while held.
        seen["held"] = [e.name for e in Ledger(lab / "fabric", "t1").entries()]
        ctx.impairments["m"].restore()
        return {"jct_seconds": 0.01}

    res = trials.run(
        trial, topology=_topology(), repetitions=1, lab_dir=lab, impairments=[_manual()]
    )
    assert seen["held"] == ["m"]
    assert store["m"].calls == ["inject", "restore", "verify"]
    assert res.impairments and res.impairments[0]["name"] == "m"
    assert res.results.artifacts["impairments"]["fired"] == 1
    assert not Ledger(lab / "fabric", "t1").path.exists()


def test_trial_start_trigger_fires_each_trial(lab, store):
    spec = ImpairmentSpec(
        name="a",
        kind="fake",
        target={"id": "a"},
        trigger={"anchor": {"kind": "trial_start"}, "tolerance": 0.5},
    )
    res = trials.run(
        lambda: {"jct_seconds": 0.05},
        topology=_topology(),
        repetitions=3,
        lab_dir=lab,
        impairments=[spec],
    )
    assert store["a"].calls.count("inject") == 3
    assert store["a"].calls.count("restore") == 3
    assert len(res.impairments) == 3


def test_dangling_blocks_run_without_impairments(lab, store):
    _dangle(lab)
    with pytest.raises(DanglingImpairments):
        trials.run(lambda: {"jct_seconds": 0.01}, topology=_topology(), repetitions=1, lab_dir=lab)
    res = trials.run(
        lambda: {"jct_seconds": 0.01},
        topology=_topology(),
        repetitions=1,
        lab_dir=lab,
        ignore_dangling_impairments=True,
    )
    assert res.results.artifacts["impairments"]["ignored_dangling"][0]["name"] == "old"
    assert any("left applied by run r0" in w for w in res.results.warnings)


def test_dangling_entry_in_another_hierarchy_blocks_trials_run(lab, store, tmp_path):
    # A CLI run on a library topology ledgers into the library; trials.run()
    # writes to the lab. Preflight reads both, so the library entry blocks.
    _dangle(tmp_path)  # tmp_path / "fabric" is the library
    with pytest.raises(DanglingImpairments, match=r"fabric[/\\]impairments[/\\]t1\.yaml") as exc:
        trials.run(lambda: {"jct_seconds": 0.01}, topology=_topology(), repetitions=1, lab_dir=lab)
    assert str(tmp_path / "fabric" / "impairments" / "t1.yaml") in str(exc.value)
    assert [e.name for e in exc.value.entries] == ["old"]
    res = trials.run(
        lambda: {"jct_seconds": 0.01},
        topology=_topology(),
        repetitions=1,
        lab_dir=lab,
        ignore_dangling_impairments=True,
    )
    assert [e["name"] for e in res.results.artifacts["impairments"]["ignored_dangling"]] == ["old"]
    # The write target is unchanged: nothing was written to the lab's ledger.
    assert not Ledger(lab / "fabric", "t1").path.exists()


def test_dangling_blocks_a_stored_run_and_leaves_no_run_dir(lab, store, tmp_path):
    from fabricgym.trials import FileSystemRepository

    _dangle(lab)
    with pytest.raises(DanglingImpairments):
        trials.run(
            lambda: {"jct_seconds": 0.01},
            topology=_topology(),
            repetitions=1,
            lab_dir=lab,
            storage=FileSystemRepository(results_root=tmp_path / "results"),
        )
    runs = tmp_path / "results" / "runs"
    assert not runs.exists() or not any(runs.iterdir())
    assert not (tmp_path / "results" / "debug").exists()


def test_failing_trial_still_restores(lab, store):
    def trial(ctx):
        ctx.impairments["m"].inject()
        raise RuntimeError("trial blew up")

    with pytest.raises(WorkloadError, match="trial blew up"):
        trials.run(trial, topology=_topology(), repetitions=1, lab_dir=lab, impairments=[_manual()])
    assert store["m"].calls[-2:] == ["restore", "verify"]
    assert not Ledger(lab / "fabric", "t1").path.exists()


def test_failing_trial_keeps_its_error_over_a_failing_restore(lab, store):
    store["m"] = FakeImpairment({"id": "m"}, fail_restore=True)

    def trial(ctx):
        ctx.impairments["m"].inject()
        raise RuntimeError("trial blew up")

    with pytest.raises(WorkloadError, match="trial blew up"):
        trials.run(trial, topology=_topology(), repetitions=1, lab_dir=lab, impairments=[_manual()])
    assert [e.name for e in Ledger(lab / "fabric", "t1").entries()] == ["m"]


def test_restore_failure_fails_an_otherwise_good_run(lab, store):
    store["m"] = FakeImpairment({"id": "m"}, fail_restore=True)

    def trial(ctx):
        ctx.impairments["m"].inject()
        return {"jct_seconds": 0.01}

    with pytest.raises(ImpairmentError):
        trials.run(trial, topology=_topology(), repetitions=1, lab_dir=lab, impairments=[_manual()])
    assert [e.name for e in Ledger(lab / "fabric", "t1").entries()] == ["m"]


def test_storage_writes_impairments_json(lab, store, tmp_path):
    from fabricgym.trials import FileSystemRepository

    seen: dict[str, Any] = {}

    def trial(ctx):
        ctx.impairments["m"].inject()  # restored at close
        seen["owner_run"] = Ledger(lab / "fabric", "t1").entries()[0].owner.run_id
        return {"jct_seconds": 0.01}

    res = trials.run(
        trial,
        topology=_topology(),
        repetitions=1,
        lab_dir=lab,
        storage=FileSystemRepository(results_root=tmp_path / "results"),
        impairments=[_manual()],
    )
    written = list((tmp_path / "results").rglob("impairments.json"))
    assert len(written) == 1 and written[0].parent.name == res.results.run_id
    assert json.loads(written[0].read_text())["firings"][0]["name"] == "m"
    assert res.results.artifacts["impairments"]["declared"] == 1
    # The ledger names the run by its granted directory, not a pre-scope id.
    assert seen["owner_run"] == res.results.run_id


def test_run_without_impairments_is_unchanged(lab, store, tmp_path):
    from fabricgym.trials import FileSystemRepository

    res = trials.run(
        lambda: {"jct_seconds": 0.01},
        topology=_topology(),
        repetitions=1,
        lab_dir=lab,
        storage=FileSystemRepository(results_root=tmp_path / "results"),
    )
    assert res.impairments == []
    assert "impairments" not in res.results.artifacts
    assert list((tmp_path / "results").rglob("impairments.json")) == []


def test_firing_is_emitted_as_a_span_before_the_collector_stops(lab, store, tmp_path, monkeypatch):
    """R13-WIRING: trials.run() hands its collector to the session, which emits at close."""
    from fabricgym._application import trials as trials_mod
    from fabricgym.trials import FileSystemRepository

    events: list[str] = []
    emitted: list[Any] = []

    class FakeCollection(_Otel):
        endpoint = "http://127.0.0.1:1"

        def __init__(self, **kw: Any) -> None:
            super().__init__(events)

        def emit_spans(self, spans: Any) -> None:
            events.append("emit_spans")
            emitted.extend(spans)

    monkeypatch.setattr(trials_mod, "_otel_collection_cls", lambda: FakeCollection)

    def trial(ctx):
        ctx.impairments["m"].inject()
        ctx.impairments["m"].restore()
        return {"jct_seconds": 0.01}

    trials.run(
        trial,
        topology=_topology(),
        repetitions=1,
        lab_dir=lab,
        otel=True,
        storage=FileSystemRepository(results_root=tmp_path / "results"),
        impairments=[_manual()],
    )
    assert [s.name for s in emitted] == ["impairment.m"]
    assert emitted[0].attributes["impairment.status"] == "fired"
    assert events.index("emit_spans") < events.index("otel.stop")


def test_unconfigured_lab_dir_is_refused(lab, store, tmp_path):
    (tmp_path / "elsewhere" / "fabric").mkdir(parents=True)
    with pytest.raises(LabDirError, match="not a configured lab dir"):
        trials.run(
            lambda: {"jct_seconds": 0.01},
            topology=_topology(),
            repetitions=1,
            lab_dir=tmp_path / "elsewhere",
        )


# --- orchestrator Phase 3 ordering (R8-PHASE3) ---


class _Otel:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def start(self) -> None:
        self.events.append("otel.start")

    def stop(self) -> OtelReport:
        self.events.append("otel.stop")
        return OtelReport(manifest_block={"status": "ok"}, warnings=())

    def abort(self) -> None:
        self.events.append("otel.abort")


class _Recording(FakeImpairment):
    """Logs its actions into the shared event list, to order them against otel."""

    def __init__(self, events: list[str], **kw: Any) -> None:
        super().__init__({"id": "m"}, **kw)
        self.events = events

    def inject(self):
        self.events.append("inject")
        return super().inject()

    def restore(self):
        self.events.append("restore")
        return super().restore()


def _orchestrated(tmp_path, events, *, fail_restore=False, workload_raises=None, run_dir=None):
    store: dict[str, FakeImpairment] = {"m": _Recording(events, fail_restore=fail_restore)}
    reg = ImpairmentRegistry()
    reg.register(fake_definition(adapters=store))
    session = ImpairmentSession(
        [_manual()],
        topology=None,
        ledger=Ledger(tmp_path / "fabric", "t1"),
        run_id="r",
        registry=reg,
        event_fidelity={},
        callback_run=True,
    )
    session.preflight()
    session.validate()
    session.set_run_dir(run_dir)

    runner = Mock()

    def run(*_a: Any) -> WorkloadMetrics:
        events.append("run")
        session.handles["m"].inject()
        if workload_raises is not None:
            raise workload_raises
        return WorkloadMetrics(jct_seconds=1.0)

    runner.run.side_effect = run
    orch = RunOrchestrator(workload_runner=runner, otel=_Otel(events), impairments=session)
    experiment = Run(
        name="exp",
        topology=_topology(),
        workload=trials_workload(),
    )
    return orch, experiment


def trials_workload():
    from fabricgym._domain.workload import Workload
    from fabricgym._infrastructure.workloads.callback import (
        QUALIFIED_NAME,
        register_callback_definition,
    )

    register_callback_definition()
    return Workload(kind=QUALIFIED_NAME, message_sizes_mb=[1.0], repetitions=1)


def test_close_restores_before_otel_stop(tmp_path):
    events: list[str] = []
    orch, experiment = _orchestrated(tmp_path, events)
    orch.execute(experiment)
    assert events == ["otel.start", "run", "inject", "restore", "otel.stop"]


def test_workload_failure_restores_before_a_single_abort(tmp_path):
    events: list[str] = []
    orch, experiment = _orchestrated(tmp_path, events, workload_raises=RuntimeError("rank died"))
    with pytest.raises(RuntimeError, match="rank died"):
        orch.execute(experiment)
    assert events == ["otel.start", "run", "inject", "restore", "otel.abort"]


def test_close_time_restore_failure_aborts_otel_exactly_once(tmp_path):
    events: list[str] = []
    orch, experiment = _orchestrated(tmp_path, events, fail_restore=True)
    with pytest.raises(ImpairmentError):
        orch.execute(experiment)
    assert events.count("otel.abort") == 1
    assert "otel.stop" not in events
    assert events.index("restore") < events.index("otel.abort")


def test_close_write_failure_never_replaces_the_workload_error(tmp_path, caplog):
    """close(raise_errors=False) can still raise (writing impairments.json): logged, not raised."""
    events: list[str] = []
    orch, experiment = _orchestrated(
        tmp_path,
        events,
        workload_raises=RuntimeError("rank died"),
        run_dir=tmp_path / "no-such-run-dir",  # the impairments.json write fails
    )
    with pytest.raises(RuntimeError, match="rank died"):
        orch.execute(experiment)
    assert events.count("otel.abort") == 1
    assert events.index("restore") < events.index("otel.abort")
    assert not (tmp_path / "no-such-run-dir").exists()


# --- a failed fire stops the workload early; the impairment stays the outcome ---


def _cancellable(tmp_path, events, *, honour_cancel=True):
    store: dict[str, FakeImpairment] = {"t": FakeImpairment({"id": "t"}, fail_inject=True)}
    reg = ImpairmentRegistry()
    reg.register(fake_definition(adapters=store))
    spec = ImpairmentSpec(
        name="t",
        kind="fake",
        target={"id": "t"},
        trigger={"anchor": {"kind": "run_start"}, "offset": 0.0, "tolerance": 0.5},
    )
    session = ImpairmentSession(
        [spec],
        topology=None,
        ledger=Ledger(tmp_path / "fabric", "t1"),
        run_id="r",
        registry=reg,
        event_fidelity={},
        callback_run=False,
    )
    session.preflight()
    session.validate()
    cancelled: list[str] = []
    session.add_cancel_hook(cancelled.append)

    def run(*_a: Any) -> WorkloadMetrics:
        events.append("run")
        if honour_cancel and cancelled:
            raise WorkloadError("the workload was stopped early")
        return WorkloadMetrics(jct_seconds=1.0)

    runner = Mock()
    runner.run.side_effect = run
    orch = RunOrchestrator(workload_runner=runner, otel=_Otel(events), impairments=session)
    return orch, Run(name="exp", topology=_topology(), workload=trials_workload())


def test_a_workload_stopped_by_a_failed_inject_fails_with_the_impairment_error(tmp_path):
    events: list[str] = []
    orch, experiment = _cancellable(tmp_path, events)
    with pytest.raises(ImpairmentError, match="'t' inject failed") as err:
        orch.execute(experiment)
    assert isinstance(err.value.__cause__, WorkloadError)
    assert events == ["otel.start", "run", "otel.abort"]


def test_a_workload_that_ignores_the_cancel_still_fails_at_close(tmp_path):
    events: list[str] = []
    orch, experiment = _cancellable(tmp_path, events, honour_cancel=False)
    with pytest.raises(ImpairmentError, match="'t' inject failed"):
        orch.execute(experiment)
    assert events.count("otel.abort") == 1 and "otel.stop" not in events


def test_a_cancel_the_session_has_not_recorded_yet_is_still_the_outcome(tmp_path):
    """A failure on the publishing thread can stop the workload before its error is recorded."""
    events: list[str] = []
    orch, experiment = _cancellable(tmp_path, events)
    session = orch._impairments
    session._specs = []  # nothing fires, so close() has no error of its own to raise

    def run(*_a: Any) -> WorkloadMetrics:
        events.append("run")
        session._cancelled = "impairment 't' inject failed: boom"
        raise WorkloadError("the workload was stopped early")

    orch.workload_runner.run.side_effect = run
    with pytest.raises(ImpairmentError, match="'t' inject failed: boom") as err:
        orch.execute(experiment)
    assert isinstance(err.value.__cause__, WorkloadError)
