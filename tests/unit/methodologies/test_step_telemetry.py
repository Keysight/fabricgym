import json

import pytest
from typer.testing import CliRunner

from fabricgym import methodologies as ex
from fabricgym import reporting
from fabricgym._cli import experiment as cli
from fabricgym._cli.experiment import experiment_app
from fabricgym._methodologies import registry as registry_mod
from fabricgym._methodologies import step as step_mod
from tests.unit.methodologies.conftest import make_methodology
from tests.unit.methodologies.fixtures import deployed_two_hosts

pytestmark = pytest.mark.unit


def _ctx(tmp_path, **kwargs):
    step = ex.Step("s1", reporting.Slot("v-1", "V", "pick", ()), {}, ex.CallbackWorkload("go"))
    return ex.StepContext(
        ex.Target("lab", deployed_two_hosts(), tmp_path), None, step, {}, [], **kwargs
    )


@pytest.fixture
def seen(monkeypatch):
    got = {}
    monkeypatch.setattr(step_mod, "_trials_run", lambda trial, **kw: got.update(kw))
    return got


def test_run_trials_forwards_telemetry(tmp_path, seen):
    telemetry, manager = object(), object()
    ctx = _ctx(tmp_path, telemetry=telemetry, telemetry_manager=manager)
    ctx.run_trials(lambda: None, name="n", repetitions=1)
    assert seen["telemetry"] is telemetry
    assert seen["telemetry_manager"] is manager


def test_entry_kwargs_win(tmp_path, seen):
    ctx = _ctx(tmp_path, telemetry=object(), telemetry_manager=object())
    ctx.run_trials(lambda: None, name="n", repetitions=1, telemetry=None)
    assert seen["telemetry"] is None


def test_defaults_keep_telemetry_off(tmp_path, seen):
    _ctx(tmp_path).run_trials(lambda: None, name="n", repetitions=1)
    assert seen["telemetry"] is None
    assert seen["telemetry_manager"] is None


def test_step_cmd_builds_telemetry(tmp_path, monkeypatch, write_record, registry):
    built = {}

    def entry(ctx, args):
        built["ctx"] = ctx
        ctx.run_trials(lambda: None, name="n", repetitions=1)

    registry._methodologies.clear()
    registry.register(make_methodology(callback_workloads={"go": entry}))
    loaded = write_record()
    default = registry_mod.default_methodology_registry
    monkeypatch.setattr(default, "_methodologies", dict(registry._methodologies))
    step = ex.Step("s1", reporting.Slot("v-1", "V", "pick", ()), {}, ex.CallbackWorkload("go"))
    spec = tmp_path / "s1.json"
    spec.write_text(json.dumps(ex.step_to_dict(step)))
    manager = object()
    monkeypatch.setattr(
        "fabricgym._infrastructure.telemetry.factory.create_telemetry_manager",
        lambda *a, **k: manager,
    )
    monkeypatch.setattr(step_mod, "_trials_run", lambda trial, **kw: None)
    monkeypatch.setattr(cli, "discover", lambda *a, **k: None)
    monkeypatch.setattr(cli, "results_root", lambda: tmp_path / "results")
    monkeypatch.setattr(
        cli,
        "build_target",
        lambda loaded: ex.Target("lab", deployed_two_hosts(), tmp_path),
    )
    result = CliRunner().invoke(experiment_app, ["step", "c1", "s1", "--spec", str(spec)])
    assert result.exit_code == 0, result.output
    ctx = built["ctx"]
    assert ctx.telemetry.enabled is True
    assert ctx.telemetry_manager is manager
