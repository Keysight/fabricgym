"""Impairments in the experiment record: kept, checked without hardware, merged into every run."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from fabricgym import methodologies as ex
from fabricgym import reporting
from fabricgym._domain.impairments.registry import default_registry
from fabricgym._domain.impairments.spec import ImpairmentSpec
from fabricgym._methodologies import record, runner
from fabricgym._methodologies import step as step_mod
from fabricgym._methodologies.registry import MethodologyRegistry
from tests.fabric_paths_helpers import pin, pinned_paths
from tests.impairment_fakes import fake_definition
from tests.unit.application.helpers import minimal_deployed
from tests.unit.methodologies.conftest import make_methodology
from tests.unit.methodologies.fixtures import deployed_two_hosts
from tests.unit.methodologies.helpers import FakeFabricgym

pytestmark = pytest.mark.unit

RUN_START = {"anchor": {"kind": "run_start"}, "tolerance": 1.0}
CAP = {
    "name": "cap-l1-eth3",
    "kind": "clab-rate",
    "target": {"node": "l1", "interface": "eth3"},
    "params": {"rate": "1gbit"},
    "trigger": RUN_START,
}


def _build(tmp_path, registry, impairments=None, **kw):
    return record.build_record(
        "test.sweep",
        name="c1",
        target="clos@lab",
        param_flags=("values=[1]",),
        root=tmp_path / "results",
        cwd=tmp_path,
        registry=registry,
        impairments=impairments,
        **kw,
    )


def _step(name="s1", run=None, impairments=()):
    return ex.Step(
        name,
        reporting.Slot("v-1", "", "pick", ()),
        {"sweep.value": "1", "sweep.label": "x"},
        run or ex.RegisteredWorkload("traffic"),
        tuple(impairments),
    )


def _plan_of(step):
    return lambda p, f, d: ex.Next((step,), complete=True)


def _target(loaded):
    return ex.Target("clos@lab", deployed_two_hosts(), loaded.directory, runner=lambda *a: "")


def test_record_keeps_impairments_and_preset(tmp_path):
    registry = MethodologyRegistry()
    registry.register(make_methodology(presets=(ex.Preset("p", "P", "d"),)))
    loaded = _build(tmp_path, registry, impairments=[CAP], preset="p")
    assert loaded.record.impairments == [CAP]
    assert "preset: p" in loaded.text


def test_record_without_impairments_renders_as_before(tmp_path, registry):
    for given in (None, []):
        loaded = _build(tmp_path, registry, impairments=given)
        assert "impairments:" not in loaded.text and "preset" not in loaded.text


def test_check_static_refuses_a_non_run_start_anchor(tmp_path, registry):
    bad = {**CAP, "trigger": {"anchor": {"kind": "trial_start"}, "tolerance": 1.0}}
    loaded = _build(tmp_path, registry, impairments=[bad])
    with pytest.raises(runner.Refused) as exc:
        runner.check_static(loaded, deployed_two_hosts())
    assert (
        "impairments[0] 'cap-l1-eth3': record impairments must anchor on run_start "
        "(they apply to every run)"
    ) in exc.value.problems


@pytest.mark.parametrize(
    "bad",
    [
        {**CAP, "trigger": {"anchor": {"kind": "trial_start"}, "tolerance": 1.0}},
        {k: v for k, v in CAP.items() if k != "trigger"},
    ],
    ids=["trial_start", "no_trigger"],
)
def test_check_static_gives_one_problem_per_bad_anchor(tmp_path, registry, bad):
    loaded = _build(tmp_path, registry, impairments=[bad])
    with pytest.raises(runner.Refused) as exc:
        runner.check_static(loaded, deployed_two_hosts())
    assert exc.value.problems == [
        "impairments[0] 'cap-l1-eth3': record impairments must anchor on run_start "
        "(they apply to every run)"
    ]


def test_check_static_refuses_an_unknown_kind_and_a_bad_target(tmp_path, registry):
    unknown = {**CAP, "name": "a", "kind": "nope"}
    off = {**CAP, "name": "b", "target": {"node": "zz", "interface": "eth3"}}
    loaded = _build(tmp_path, registry, impairments=[unknown, off])
    with pytest.raises(runner.Refused) as exc:
        runner.check_static(loaded, deployed_two_hosts())
    text = "\n".join(exc.value.problems)
    assert "impairment 'a'" in text and "nope" in text
    assert "impairment 'b'" in text and "zz" in text


def test_check_static_accepts_a_good_record_impairment(tmp_path, registry):
    runner.check_static(_build(tmp_path, registry, impairments=[CAP]), deployed_two_hosts())


def test_check_static_refuses_a_name_a_declared_step_impairment_uses(tmp_path, registry):
    declared = {**CAP, "target": {"node": "l1", "interface": "eth2"}}
    registry._methodologies.clear()
    registry.register(make_methodology(plan=_plan_of(_step(impairments=[declared]))))
    loaded = _build(tmp_path, registry, impairments=[CAP])
    prepared = runner.prepare(loaded, _target(loaded), tmp_path / "results")
    with pytest.raises(runner.Refused, match="cap-l1-eth3"):
        runner.preview(loaded, prepared, tmp_path / "results")
    assert runner.record_clashes(loaded, [_step(impairments=[declared])])


def test_a_step_impairment_on_the_same_kind_and_target_clashes(tmp_path, registry):
    declared = {**CAP, "name": "other"}
    loaded = _build(tmp_path, registry, impairments=[CAP])
    (problem,) = runner.record_clashes(loaded, [_step(impairments=[declared])])
    assert "other" in problem and "cap-l1-eth3" in problem


def test_workload_step_file_holds_step_then_record_impairments(tmp_path, registry, results):
    own = {
        "name": "own",
        "kind": "clab-rate",
        "target": {"node": "l1", "interface": "eth2"},
        "params": {"rate": "2gbit"},
        "trigger": RUN_START,
    }
    registry._methodologies.clear()
    registry.register(make_methodology(plan=_plan_of(_step(impairments=[own]))))
    loaded = record.write_record(_build(tmp_path, registry, impairments=[CAP]))
    fake = FakeFabricgym(results)
    target = _target(loaded)
    prepared = runner.prepare(loaded, target, results.parent)
    rc = runner.run(
        loaded,
        target,
        prepared,
        root=results.parent,
        execute=fake,
        sleep=lambda s: None,
        echo=lambda s: None,
    )
    assert rc == 0
    argv = fake.calls[0][0]
    path = Path(argv[argv.index("--impairments") + 1])
    assert yaml.safe_load(path.read_text()) == {"impairments": [own, CAP]}


def test_workload_step_with_only_record_impairments_gets_a_file(tmp_path, registry, results):
    loaded = record.write_record(_build(tmp_path, registry, impairments=[CAP]))
    fake = FakeFabricgym(results)
    target = _target(loaded)
    prepared = runner.prepare(loaded, target, results.parent)
    runner.run(
        loaded,
        target,
        prepared,
        root=results.parent,
        execute=fake,
        sleep=lambda s: None,
        echo=lambda s: None,
    )
    argv = fake.calls[0][0]
    path = Path(argv[argv.index("--impairments") + 1])
    assert yaml.safe_load(path.read_text()) == {"impairments": [CAP]}


def _ctx(tmp_path, **kw):
    step = _step(run=ex.CallbackWorkload("go"))
    return step_mod.StepContext(
        ex.Target("lab", deployed_two_hosts(), tmp_path), None, step, {}, **kw
    )


def _spec(name):
    return ImpairmentSpec.model_validate({**CAP, "name": name})


def test_trial_step_run_trials_appends_record_impairments(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(step_mod, "_trials_run", lambda trial, **kw: seen.append(kw))
    a, b, c = _spec("a"), _spec("b"), _spec("c")
    _ctx(tmp_path, impairments=[a], extra_impairments=[b]).run_trials(
        lambda: None, name="n", repetitions=1, impairments=[c]
    )
    _ctx(tmp_path, impairments=[a], extra_impairments=[b]).run_trials(
        lambda: None, name="n", repetitions=1
    )
    _ctx(tmp_path, impairments=[], extra_impairments=[]).run_trials(
        lambda: None, name="n", repetitions=1
    )
    assert [kw["impairments"] for kw in seen] == [[c, b], [a, b], None]


def test_record_impairments_parses_the_record(tmp_path, registry):
    loaded = _build(tmp_path, registry, impairments=[CAP])
    (spec,) = step_mod.record_impairments(loaded)
    assert spec.name == "cap-l1-eth3" and spec.kind == "clab-rate"


def test_runtime_name_clash_fails_the_step_with_the_validation_message(
    tmp_path, registry, monkeypatch
):
    from fabricgym._application.impairments.validation import ImpairmentValidationError

    library = tmp_path / "workspace" / "fabric"
    library.mkdir(parents=True)
    pin(monkeypatch, pinned_paths(library))
    monkeypatch.setattr(default_registry, "_defs", {})
    default_registry.register(fake_definition(adapters={}))
    monkeypatch.setattr(default_registry, "discover_plugins", lambda: None)

    def fake(name, id_):
        return ImpairmentSpec(name=name, kind="fake", target={"id": id_})

    ctx = step_mod.StepContext(
        ex.Target("lab", minimal_deployed("t1"), tmp_path, lab_dir=library.parent),
        None,
        _step(run=ex.CallbackWorkload("go")),
        {},
        [],
        extra_impairments=[fake("fail", "a")],
    )
    with pytest.raises(ImpairmentValidationError, match="'fail'"):
        ctx.run_trials(lambda: None, name="n", repetitions=1, impairments=[fake("fail", "b")])
