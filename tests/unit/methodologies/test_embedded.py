"""`methodologies.Embedded`: a methodology's steps driven from the embedder's own process."""

import json
from contextlib import contextmanager

import pytest

from fabricgym import methodologies as ex
from fabricgym import reporting, testing
from fabricgym._methodologies import record
from fabricgym._methodologies import step as step_mod
from fabricgym._methodologies.done import results_root
from fabricgym._methodologies.registry import MethodologyRegistry
from tests.unit.methodologies.conftest import make_methodology
from tests.unit.methodologies.fixtures import deployed_two_hosts

pytestmark = pytest.mark.unit


def _callback_plan(params, facts, done):
    steps = tuple(
        ex.Step(
            f"v-{v}-1",
            reporting.Slot(f"v-{v}", f"Value {v}", "pick", (v,)),
            {"sweep.value": str(v), "sweep.label": params.label},
            ex.CallbackWorkload("go"),
        )
        for v in params.values
    )
    return ex.Next(steps, complete=True)


def _writes_a_run(ctx, args):
    ctx.run_trials(lambda context: None, name=ctx.step.name, repetitions=1)


@pytest.fixture
def trials(monkeypatch, tmp_path):
    """`fabricgym.trials.run` replaced: it writes one finished run with the tags it is
    given, under the standard results root it sees, and records its keyword args."""
    calls = []
    # Elsewhere by default: the embedder's results root must be the one the run sees.
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path / "elsewhere"))

    def run(trial, **kw):
        calls.append(kw)
        base = results_root() / "runs"
        base.mkdir(parents=True, exist_ok=True)
        testing.finished_run(base, f"2026-10-01T10-00-{len(calls):02d}", tags=kw["tags"])

    monkeypatch.setattr(step_mod, "_trials_run", run)
    return calls


def _embedded(tmp_path, *, preset=None, **kw):
    methodology = make_methodology(
        plan=_callback_plan, callback_workloads={"go": _writes_a_run}, **kw
    )
    return ex.Embedded(
        methodology,
        {"values": [1, 2]},
        deployed_two_hosts(),
        experiment="c1",
        results_root=tmp_path / "results",
        preset=preset,
    )


def test_record_matches_experiment_create(tmp_path):
    presets = (ex.Preset("small", "Small", "One repeat", params={"label": "p"}),)
    emb = _embedded(tmp_path, presets=presets, preset="small")
    registry = MethodologyRegistry()
    registry.register(make_methodology(presets=presets))
    created = record.write_record(
        record.build_record(
            "test.sweep",
            name="c1",
            target=deployed_two_hosts().name,
            param_flags=("values=[1, 2]",),
            preset="small",
            root=tmp_path / "cli",
            cwd=tmp_path,
            registry=registry,
        )
    )
    written = record.load_record(tmp_path / "results", "c1", registry=registry)
    assert written.record.model_dump(exclude={"created"}) == created.record.model_dump(
        exclude={"created"}
    )
    assert written.params == created.params
    assert emb.experiment == "c1"


def test_existing_record_with_the_same_params_is_reused(tmp_path, trials):
    first = _embedded(tmp_path)
    first.prepare()
    first.run_step("v-1-1")
    again = _embedded(tmp_path)
    again.prepare()
    assert [s.name for s in again.steps()] == ["v-2-1"]


def test_existing_record_with_other_params_is_refused(tmp_path):
    _embedded(tmp_path)
    with pytest.raises(ex.RecordError, match="already exists"):
        ex.Embedded(
            make_methodology(plan=_callback_plan, callback_workloads={"go": _writes_a_run}),
            {"values": [3]},
            deployed_two_hosts(),
            experiment="c1",
            results_root=tmp_path / "results",
        )


def test_steps_follow_plan_and_skip_done(tmp_path, trials):
    emb = _embedded(tmp_path)
    assert emb.prepare() == []
    assert [s.name for s in emb.steps()] == ["v-1-1", "v-2-1"]
    emb.run_step("v-1-1")
    assert [s.name for s in emb.steps()] == ["v-2-1"]


def test_run_step_passes_embedder_telemetry(tmp_path, trials):
    seen = {}

    def entry(ctx, args):
        seen["ctx"] = ctx
        _writes_a_run(ctx, args)

    telemetry, manager = object(), object()
    emb = ex.Embedded(
        make_methodology(plan=_callback_plan, callback_workloads={"go": entry}),
        {"values": [1]},
        deployed_two_hosts(),
        experiment="c1",
        results_root=tmp_path / "results",
        telemetry=telemetry,
        telemetry_manager=manager,
    )
    emb.prepare()
    emb.run_step("v-1-1")
    assert seen["ctx"].telemetry_manager is manager
    assert seen["ctx"].telemetry is telemetry
    assert trials[0]["telemetry_manager"] is manager


def test_workload_step_refused(tmp_path):
    emb = ex.Embedded(
        make_methodology(),  # plans RegisteredWorkload steps
        {"values": [1]},
        deployed_two_hosts(),
        experiment="c1",
        results_root=tmp_path / "results",
    )
    with pytest.raises(ex.MethodologyError) as caught:
        emb.prepare()
    assert "v-1-1" in str(caught.value)
    assert "an embedder cannot run registered-workload steps" in str(caught.value)


def test_refused_requires(tmp_path):
    emb = _embedded(tmp_path, requires=lambda params, topology: ["needs two spines"])
    with pytest.raises(ex.Refused) as caught:
        emb.prepare()
    assert caught.value.problems == ["target t: needs two spines"]


def test_step_failure_raises(tmp_path, trials):
    def boom(ctx, args):
        raise RuntimeError("the fabric fell over")

    emb = ex.Embedded(
        make_methodology(plan=_callback_plan, callback_workloads={"go": boom}),
        {"values": [1]},
        deployed_two_hosts(),
        experiment="c1",
        results_root=tmp_path / "results",
    )
    emb.prepare()
    with pytest.raises(ex.StepFailed) as caught:
        emb.run_step("v-1-1")
    assert caught.value.name == "v-1-1"
    assert "the fabric fell over" in caught.value.reason
    assert [s.name for s in emb.steps()] == ["v-1-1"]


def test_run_without_a_readable_run_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(step_mod, "_trials_run", lambda trial, **kw: None)  # writes nothing
    emb = _embedded(tmp_path)
    emb.prepare()
    with pytest.raises(ex.StepFailed, match="no new finished run"):
        emb.run_step("v-1-1")


def test_unknown_step_fails(tmp_path, trials):
    emb = _embedded(tmp_path)
    emb.prepare()
    with pytest.raises(ex.StepFailed, match="no pending step"):
        emb.run_step("v-9-1")


def test_checks_capture_and_verify(tmp_path):
    state = {"n": 0}
    check = ex.Check(
        "same",
        capture=lambda target, params: state["n"],
        verify=lambda target, params, ref: (
            [] if state["n"] == ref else [ex.Problem(f"n is {state['n']}, was {ref}")]
        ),
    )
    emb = _embedded(tmp_path, checks=(check,))
    emb.prepare()
    emb.capture_checks()
    assert emb.verify_checks() == []
    state["n"] = 1
    assert emb.verify_checks() == ["same: n is 1, was 0"]


@contextmanager
def _registered(report):
    from fabricgym._reporting.report import default_report_registry

    default_report_registry.register(report)
    try:
        yield
    finally:
        default_report_registry._reports.pop(report.id, None)


def test_report_generates_over_experiment_runs(tmp_path, trials):
    emb = _embedded(tmp_path)
    emb.prepare()
    for step in emb.steps():
        emb.run_step(step.name)
    assert emb.steps() == ()
    with _registered(reporting.Report("test.report", "Test", sections=[])):
        result = emb.report(tmp_path / "out")
    sidecar = json.loads(result.sidecar_path.read_text())
    assert len(sidecar["provenance"]) == 2


def test_callback_gets_the_resolved_params_and_the_record_locks(tmp_path, trials):
    seen = {}

    def entry(ctx, args):
        seen["params"] = ctx.params
        _writes_a_run(ctx, args)

    def build():
        return ex.Embedded(
            make_methodology(
                plan=_callback_plan,
                callback_workloads={"go": entry},
                resolve=lambda params, facts: params.model_copy(update={"label": "resolved"}),
            ),
            {"values": [1, 2]},
            deployed_two_hosts(),
            experiment="c1",
            results_root=tmp_path / "results",
        )

    emb = build()
    emb.prepare()
    emb.run_step("v-1-1")
    assert seen["params"].label == "resolved"
    registry = MethodologyRegistry()
    registry.register(make_methodology())
    frozen = record.load_record(tmp_path / "results", "c1", registry=registry)
    assert frozen.record.params["label"] == "resolved"
    assert frozen.record.requested == {"values": [1, 2], "repeats": 1, "label": "x"}
    events = [json.loads(line) for line in (emb.directory / "experiment.jsonl").open()]
    assert [e["sha256"] for e in events if e["event"] == "start"] == [frozen.sha256]
    # A rerun with the same params reuses the frozen record and resumes.
    again = build()
    again.prepare()
    assert [s.name for s in again.steps()] == ["v-2-1"]
    # An edit after the first run is refused, as the CLI refuses it.
    path = emb.directory / "experiment.yaml"
    path.write_text(path.read_text().replace("label: resolved", "label: edited"))
    with pytest.raises(ex.Refused, match="edited after its first run"):
        build().prepare()


def test_record_target_is_the_given_label(tmp_path):
    emb = ex.Embedded(
        make_methodology(plan=_callback_plan, callback_workloads={"go": _writes_a_run}),
        {"values": [1]},
        deployed_two_hosts(),
        experiment="c1",
        results_root=tmp_path / "results",
        target="clos@lab",
    )
    registry = MethodologyRegistry()
    registry.register(make_methodology())
    assert record.load_record(tmp_path / "results", "c1", registry=registry).record.target == (
        "clos@lab"
    )
    assert emb.target.label == "clos@lab"


@pytest.mark.parametrize("given", ["telemetry", "telemetry_manager"])
def test_half_given_telemetry_is_refused(tmp_path, given):
    # trials.run collects only with both; one alone would run with telemetry off.
    with pytest.raises(ValueError) as caught:
        ex.Embedded(
            make_methodology(plan=_callback_plan, callback_workloads={"go": _writes_a_run}),
            {"values": [1]},
            deployed_two_hosts(),
            experiment="c1",
            results_root=tmp_path / "results",
            **{given: object()},
        )
    assert "telemetry" in str(caught.value)
    assert "telemetry_manager" in str(caught.value)
    assert not (tmp_path / "results").exists()


def test_a_registered_workload_step_planned_later_fails_the_step(tmp_path, trials):
    later = {"registered": False}

    def plan(params, facts, done):
        if later["registered"]:
            step = ex.Step(
                "r-1",
                reporting.Slot("r", "Registered", "pick", (1,)),
                {"sweep.value": "1", "sweep.label": params.label},
                ex.RegisteredWorkload("traffic", ("--duration", "1")),
            )
            return ex.Next((step,), complete=True)
        return _callback_plan(params, facts, done)

    emb = ex.Embedded(
        make_methodology(plan=plan, callback_workloads={"go": _writes_a_run}),
        {"values": [1]},
        deployed_two_hosts(),
        experiment="c1",
        results_root=tmp_path / "results",
    )
    emb.prepare()
    later["registered"] = True
    with pytest.raises(ex.StepFailed) as caught:
        emb.run_step("r-1")
    assert caught.value.name == "r-1"
    assert "registered workload 'traffic'" in caught.value.reason
    assert trials == []
