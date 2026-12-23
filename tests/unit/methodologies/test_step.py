import json

from fabricgym import methodologies as ex
from fabricgym import reporting
from fabricgym._methodologies import step as step_mod
from tests.unit.methodologies.conftest import make_methodology
from tests.unit.methodologies.fixtures import deployed_two_hosts


def _spec(tmp_path, step):
    spec = tmp_path / "s1.json"
    spec.write_text(json.dumps(ex.step_to_dict(step)))
    return spec


def test_run_step_calls_the_entry_with_filled_trials_run(
    tmp_path, monkeypatch, write_record, registry
):
    seen = {}

    def entry(ctx, args):
        seen["args"] = dict(args)
        ctx.run_trials(lambda: {"jct_seconds": 1.0}, name="n", repetitions=2)

    registry._methodologies.clear()
    registry.register(make_methodology(callback_workloads={"go": entry}))
    loaded = write_record()
    step = ex.Step(
        "s1",
        reporting.Slot("v-1", "V", "pick", (1,)),
        {"sweep.value": "1", "sweep.label": "x"},
        ex.CallbackWorkload("go", {"a": 1}),
    )
    spec = _spec(tmp_path, step)

    def fake_run(trial, **kw):
        seen["kw"] = kw
        return "result"

    monkeypatch.setattr("fabricgym._methodologies.step._trials_run", fake_run)
    target = ex.Target("lab", deployed_two_hosts(), tmp_path)
    assert step_mod.run_step(loaded, target, spec) == 0
    assert seen["args"] == {"a": 1}
    kw = seen["kw"]
    assert kw["tags"] == {
        "sweep.value": "1",
        "sweep.label": "x",
        "experiment": "c1",
        "fabricgym.methodology": "test.sweep",
    }
    assert kw["topology"] is target.topology and kw["name"] == "n" and kw["repetitions"] == 2
    assert kw["storage"] is not None


def test_step_tags_win_over_the_entrys_and_entry_impairments_win(
    tmp_path, monkeypatch, write_record, registry
):
    seen = {}

    def entry(ctx, args):
        ctx.run_trials(
            lambda: None,
            name="n",
            repetitions=1,
            tags={"experiment": "evil", "extra": "e"},
            impairments=["mine"],
        )

    registry._methodologies.clear()
    registry.register(make_methodology(callback_workloads={"go": entry}))
    loaded = write_record()
    step = ex.Step(
        "s1", reporting.Slot("v-1", "V", "pick", ()), {"k": "v"}, ex.CallbackWorkload("go")
    )
    monkeypatch.setattr(
        "fabricgym._methodologies.step._trials_run", lambda trial, **kw: seen.update(kw)
    )
    assert (
        step_mod.run_step(
            loaded, ex.Target("lab", deployed_two_hosts(), tmp_path), _spec(tmp_path, step)
        )
        == 0
    )
    assert seen["tags"]["experiment"] == "c1" and seen["tags"]["extra"] == "e"
    assert seen["impairments"] == ["mine"]


def test_run_trials_twice_is_an_error(tmp_path, monkeypatch, write_record, registry, capsys):
    def entry(ctx, args):
        ctx.run_trials(lambda: None, name="n", repetitions=1)
        ctx.run_trials(lambda: None, name="n", repetitions=1)

    registry._methodologies.clear()
    registry.register(make_methodology(callback_workloads={"go": entry}))
    loaded = write_record()
    step = ex.Step("s1", reporting.Slot("v-1", "V", "pick", ()), {}, ex.CallbackWorkload("go"))
    monkeypatch.setattr("fabricgym._methodologies.step._trials_run", lambda trial, **kw: None)
    import pytest

    with pytest.raises(RuntimeError, match="twice"):
        step_mod.run_step(
            loaded, ex.Target("lab", deployed_two_hosts(), tmp_path), _spec(tmp_path, step)
        )


def test_an_entry_that_never_runs_trials_fails(tmp_path, write_record, registry, capsys):
    registry._methodologies.clear()
    registry.register(make_methodology(callback_workloads={"go": lambda ctx, args: None}))
    loaded = write_record()
    step = ex.Step("s1", reporting.Slot("v-1", "V", "pick", ()), {}, ex.CallbackWorkload("go"))
    spec = _spec(tmp_path, step)
    assert step_mod.run_step(loaded, ex.Target("lab", deployed_two_hosts(), tmp_path), spec) == 1
    assert "never called run_trials" in capsys.readouterr().err


def test_unknown_entry_fails(tmp_path, write_record, registry, capsys):
    loaded = write_record()
    step = ex.Step("s1", reporting.Slot("v-1", "V", "pick", ()), {}, ex.CallbackWorkload("nope"))
    spec = _spec(tmp_path, step)
    assert step_mod.run_step(loaded, ex.Target("lab", deployed_two_hosts(), tmp_path), spec) == 1
    assert "nope" in capsys.readouterr().err


def test_a_workload_step_is_not_a_trial_step(tmp_path, write_record, registry, capsys):
    loaded = write_record()
    step = ex.Step(
        "s1", reporting.Slot("v-1", "V", "pick", ()), {}, ex.RegisteredWorkload("traffic")
    )
    spec = _spec(tmp_path, step)
    assert step_mod.run_step(loaded, ex.Target("lab", deployed_two_hosts(), tmp_path), spec) == 1
    assert "not a callback-workload step" in capsys.readouterr().err


def test_run_trials_empty_impairments_mean_none_and_omitted_mean_the_steps(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(
        "fabricgym._methodologies.step._trials_run",
        lambda trial, **kw: seen.append(kw["impairments"]),
    )
    step = ex.Step("s1", reporting.Slot("v-1", "V", "pick", ()), {}, ex.CallbackWorkload("go"))
    target = ex.Target("lab", deployed_two_hosts(), tmp_path)
    for passed in ([], None, "omitted"):
        ctx = step_mod.StepContext(target, {}, step, {}, ["STEP"])
        extra = {} if passed == "omitted" else {"impairments": passed}
        ctx.run_trials(lambda: None, name="n", repetitions=1, **extra)
    assert seen == [[], ["STEP"], ["STEP"]]
