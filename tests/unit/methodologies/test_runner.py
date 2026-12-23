import hashlib
import json
import os
from pathlib import Path

import pytest
import yaml
from pydantic import BaseModel

from fabricgym import methodologies as ex
from fabricgym._methodologies import record, runner
from fabricgym._methodologies.events import EventLog
from tests.unit.methodologies.conftest import add_run, make_methodology
from tests.unit.methodologies.fixtures import deployed_two_hosts
from tests.unit.methodologies.helpers import FakeFabricgym


@pytest.fixture
def setup(write_record, results):
    def make(*param_flags, **fake):
        loaded = write_record(*param_flags)
        target = ex.Target("clos@lab", deployed_two_hosts(), loaded.directory, runner=lambda *a: "")
        fake_fg = FakeFabricgym(results, **fake)
        return loaded, target, fake_fg

    return make


def _run(loaded, target, fake, results, *, prepared=None, **kw):
    if prepared is None:
        prepared = runner.prepare(loaded, target, results.parent)
    return runner.run(
        loaded,
        target,
        prepared,
        root=results.parent,
        execute=fake,
        sleep=lambda s: None,
        **{"echo": lambda s: None, **kw},
    )


def _journal(loaded: record.LoadedExperiment) -> Path:
    return loaded.directory / "experiment.jsonl"


def _events(loaded) -> list[dict]:
    return [json.loads(ln) for ln in _journal(loaded).read_text().splitlines()]


def test_runs_every_pending_step_then_the_report(setup, results):
    loaded, target, fake = setup()
    assert _run(loaded, target, fake, results) == 0
    runs = [c for c in fake.calls if c[0][0] == "run"]
    assert len(runs) == 2
    argv, cwd, env = runs[0]
    assert argv[:4] == ["run", "traffic", "--topology", "clos@lab"]
    assert "experiment=c1" in argv[argv.index("--tags") + 1]
    assert "fabricgym.methodology=test.sweep" in argv[argv.index("--tags") + 1]
    assert argv[-2:] == ["--duration", "1"]
    assert cwd == loaded.directory
    assert env["NO_COLOR"] == "1" and "FORCE_COLOR" not in env
    assert env["FABRICGYM_RESULTS_ROOT"] == str(results.parent)
    report = fake.calls[-1][0]
    assert report[:3] == ["results", "generate", "test.report"]
    assert report.count("-m") == 2
    events = [e["event"] for e in _events(loaded)]
    assert events[0] == "start" and events[-1] == "end"
    assert events.count("step") == 2 and "report" in events
    assert (loaded.directory / "logs" / "v-1-1.log").is_file()


def test_children_never_inherit_force_color(setup, results, monkeypatch):
    # The test session drops FORCE_COLOR (tests/_plain_cli_output.py): set it here,
    # as a user's shell might, so the runner's own strip is what is tested.
    monkeypatch.setenv("FORCE_COLOR", "1")
    loaded, target, fake = setup()
    assert _run(loaded, target, fake, results) == 0
    assert all("FORCE_COLOR" not in env for _argv, _cwd, env in fake.calls)


def test_steps_are_stamped_with_both_tags(setup, results):
    loaded, target, fake = setup()
    assert _run(loaded, target, fake, results) == 0
    argv = next(c[0] for c in fake.calls if c[0][0] == "run")
    tags = dict(kv.split("=", 1) for kv in argv[argv.index("--tags") + 1].split(","))
    assert tags["experiment"] == "c1"
    assert tags["fabricgym.methodology"] == "test.sweep"
    assert "campaign" not in tags


def test_rerun_of_a_complete_experiment_runs_nothing(setup, results):
    loaded, target, fake = setup()
    _run(loaded, target, fake, results)
    fake.calls.clear()
    assert _run(loaded, target, fake, results) == 0
    assert [c[0][0] for c in fake.calls] == ["results"]


def test_resume_skips_satisfied_steps(setup, results):
    loaded, target, fake = setup()
    add_run(
        results, "2026-10-12T00-00-01", {"experiment": "c1", "sweep.value": 1, "sweep.label": "x"}
    )
    assert _run(loaded, target, fake, results) == 0
    assert len([c for c in fake.calls if c[0][0] == "run"]) == 1


@pytest.mark.parametrize(
    "fake_kw, reason",
    [
        ({"rc": 3}, "exit 3"),
        ({"runs_per_step": 0}, "no new finished run"),
        ({"runs_per_step": 2}, "2 new finished runs"),
        ({"mangle": lambda t: {**t, "sweep.value": "9"}}, "slot 'v-9"),
    ],
)
def test_failed_step_stops(setup, results, fake_kw, reason):
    loaded, target, fake = setup(**fake_kw)
    assert _run(loaded, target, fake, results) == 1
    assert len([c for c in fake.calls if c[0][0] == "run"]) == 1
    events = _events(loaded)
    (step_event,) = [e for e in events if e["event"] == "step"]
    assert step_event["ok"] is False
    assert reason in step_event["reason"]


def test_continue_moves_on_but_still_exits_1(setup, results):
    loaded, target, fake = setup(rc=3)
    assert _run(loaded, target, fake, results, on_failure="continue") == 1
    assert len([c for c in fake.calls if c[0][0] == "run"]) == 2
    assert not any(c[0][0] == "results" for c in fake.calls)  # incomplete: no report


def test_a_dirty_check_stops_even_under_continue(setup, results, registry):
    dirty = ex.Check("hosts", lambda t, p: None, lambda t, p, r: [ex.Problem("GPU 0 capped")])
    registry._methodologies.clear()
    registry.register(make_methodology(checks=(dirty,)))
    loaded, target, fake = setup()
    assert _run(loaded, target, fake, results, on_failure="continue") == 1
    assert fake.calls == []  # before the first step


def test_check_runs_before_first_and_after_each(setup, results, registry):
    calls = []
    c = ex.Check("hosts", lambda t, p: "ref", lambda t, p, r: calls.append(r) or [])
    registry._methodologies.clear()
    registry.register(make_methodology(checks=(c,)))
    loaded, target, fake = setup()
    assert _run(loaded, target, fake, results) == 0
    assert calls == ["ref", "ref", "ref"]


def test_a_plan_that_never_completes_is_broken(setup, results, registry):
    registry._methodologies.clear()
    registry.register(make_methodology(plan=lambda p, f, d: ex.Next((), complete=False)))
    loaded, target, fake = setup()
    assert _run(loaded, target, fake, results) == 1
    assert "complete" in _journal(loaded).read_text()


def test_a_raising_plan_is_exit_1(setup, results, registry):
    def boom(p, f, d):
        raise ValueError("bad plan")

    registry._methodologies.clear()
    registry.register(make_methodology(plan=boom))
    loaded, target, fake = setup()
    assert _run(loaded, target, fake, results) == 1
    assert "bad plan" in _journal(loaded).read_text()


def test_closed_loop_plans_again_after_each_step(setup, results, registry):
    from fabricgym import reporting

    def search(p, f, done):
        n = len(done)
        if n >= 3:
            return ex.Next((), complete=True)
        steps = tuple(
            ex.Step(
                f"try-{i}",
                reporting.Slot(f"v-{i}", "", "pick", (i,)),
                {"sweep.value": str(i), "sweep.label": "x"},
                ex.RegisteredWorkload("traffic"),
            )
            for i in range(n + 1)
        )
        return ex.Next(steps, complete=False)

    registry._methodologies.clear()
    registry.register(make_methodology(plan=search))
    loaded, target, fake = setup()
    assert _run(loaded, target, fake, results) == 0
    assert len([c for c in fake.calls if c[0][0] == "run"]) == 3


def test_impairments_are_written_and_passed(setup, results, registry):
    from fabricgym import reporting

    imp = {
        "name": "cap",
        "kind": "gpu-power-cap",
        "target": {"hosts": ["h1"]},
        "params": {"power_limit_w": 200},
    }
    registry._methodologies.clear()
    registry.register(
        make_methodology(
            plan=lambda p, f, d: ex.Next(
                (
                    ex.Step(
                        "s1",
                        reporting.Slot("v-1", "", "pick", ()),
                        {"sweep.value": "1", "sweep.label": "x"},
                        ex.RegisteredWorkload("traffic"),
                        (imp,),
                    ),
                ),
                complete=True,
            )
        )
    )
    loaded, target, fake = setup()
    assert _run(loaded, target, fake, results) == 0
    argv = fake.calls[0][0]
    path = Path(argv[argv.index("--impairments") + 1])
    import yaml

    assert yaml.safe_load(path.read_text()) == {"impairments": [imp]}


def test_trial_steps_run_through_the_step_entry(setup, results, registry):
    from fabricgym import reporting

    registry._methodologies.clear()
    registry.register(
        make_methodology(
            callback_workloads={"go": lambda c, a: None},
            plan=lambda p, f, d: ex.Next(
                (
                    ex.Step(
                        "s1",
                        reporting.Slot("v-1", "", "pick", ()),
                        {"sweep.value": "1", "sweep.label": "x"},
                        ex.CallbackWorkload("go", {"k": 1}),
                    ),
                ),
                complete=True,
            ),
        )
    )
    loaded, target, fake = setup()
    _run(loaded, target, fake, results)
    argv = fake.calls[0][0]
    assert argv[:3] == ["experiment", "step", "c1"]
    assert argv[3] == "s1" and argv[4] == "--spec"
    assert json.loads(Path(argv[5]).read_text())["run"]["args"] == {"k": 1}


def test_interrupt_records_and_exits_130(setup, results):
    loaded, target, fake = setup()

    def interrupted(*a):
        raise KeyboardInterrupt

    assert _run(loaded, target, interrupted, results) == 130
    assert "interrupted" in _journal(loaded).read_text()


def test_static_and_live_refusals(setup, registry, results):
    registry._methodologies.clear()
    registry.register(
        make_methodology(
            requires=lambda p, t: ["needs a spine"],
            discover=lambda p, t: {"max": 1},
            validate=lambda p, f: [ex.Problem(f"value 2 above {f['max']}")],
        )
    )
    loaded, target, _ = setup()
    with pytest.raises(runner.Refused, match="needs a spine"):
        runner.check_static(loaded, target.topology)
    with pytest.raises(runner.Refused, match="above 1"):
        runner.prepare(loaded, target, results.parent)


def test_a_requires_problem_names_the_target(setup, registry):
    # The target is the operator's choice the problem is about; a wrong pick
    # must be visible in the message itself.
    registry._methodologies.clear()
    registry.register(make_methodology(requires=lambda p, t: ["needs a spine"]))
    loaded, target, _ = setup()
    with pytest.raises(runner.Refused) as refused:
        runner.check_static(loaded, target.topology)
    assert refused.value.problems == [f"target {loaded.record.target}: needs a spine"]


def test_preview_lists_steps_and_what_satisfies_them(setup, results):
    loaded, target, _ = setup()
    add_run(
        results, "2026-10-12T00-00-01", {"experiment": "c1", "sweep.value": 1, "sweep.label": "x"}
    )
    p = runner.preview(loaded, runner.prepare(loaded, target, results.parent), results.parent)
    assert [(s.name, r.run_id if r else None) for s, r in p.rows] == [
        ("v-1-1", "2026-10-12T00-00-01"),
        ("v-2-1", None),
    ]
    assert p.complete


def test_a_malformed_impairment_is_a_failed_step_not_a_crash(setup, results, registry):
    from fabricgym import reporting

    registry._methodologies.clear()
    registry.register(
        make_methodology(
            plan=lambda p, f, d: ex.Next(
                (
                    ex.Step(
                        "s1",
                        reporting.Slot("v-1", "", "pick", ()),
                        {"sweep.value": "1", "sweep.label": "x"},
                        ex.RegisteredWorkload("traffic"),
                        ({"kind": "no-such-kind"},),
                    ),
                ),
                complete=True,
            )
        )
    )
    loaded, target, fake = setup()
    said: list[str] = []
    assert _run(loaded, target, fake, results, echo=said.append) == 1
    assert fake.calls == []
    assert "impairments do not validate" in _journal(loaded).read_text()
    # the failure line points at the step's log, and the log says why
    (line,) = [s for s in said if "s1 failed" in s]
    log = Path(line.rsplit("its output is in ", 1)[1])
    assert log == loaded.directory / "logs" / "s1.log"
    assert "impairments do not validate" in log.read_text()
    assert "no-such-kind" in log.read_text()


def test_step_events_carry_exit_code_and_times(setup, results):
    loaded, target, fake = setup()
    _run(loaded, target, fake, results)
    lines = _events(loaded)
    step = next(e for e in lines if e["event"] == "step")
    assert step["exit_code"] == 0 and step["started"] and step["ended"]
    # one UTC spelling for every timestamp the log writes
    for stamp in (step["at"], step["started"], step["ended"]):
        assert stamp.endswith("Z") and len(stamp) == 20


def test_sigterm_handler_is_restored(setup, results):
    import signal

    before = signal.getsignal(signal.SIGTERM)
    loaded, target, fake = setup()
    _run(loaded, target, fake, results)
    assert signal.getsignal(signal.SIGTERM) is before


def test_a_step_failure_that_is_not_a_slot_mismatch_says_does_not_count(setup, results):
    loaded, target, fake = setup(mangle=lambda t: {**t, "sweep.value": "9"})
    _run(loaded, target, fake, results)
    events = _events(loaded)
    (step_event,) = [e for e in events if e["event"] == "step"]
    assert "does not count" in step_event["reason"]


def test_an_executor_that_raises_is_a_crashed_end_not_a_traceback(setup, results):
    loaded, target, _ = setup()

    def broken(*a):
        raise OSError("no such interpreter")

    assert _run(loaded, target, broken, results) == 1
    events = _events(loaded)
    assert events[-1]["event"] == "end" and events[-1]["outcome"] == "crashed"
    assert "no such interpreter" in events[-1]["reason"]


def test_a_scan_failure_is_not_blamed_on_the_plan(setup, results, monkeypatch):
    loaded, target, fake = setup()
    prepared = runner.prepare(loaded, target, results.parent)

    def bad_scan(*a):
        raise OSError("disk gone")

    monkeypatch.setattr(runner, "scan_done", bad_scan)
    assert _run(loaded, target, fake, results, prepared=prepared) == 1
    text = _journal(loaded).read_text()
    assert "disk gone" in text and "the plan raised" not in text


def test_default_execute_forwards_exactly_one_sigint(tmp_path, monkeypatch):
    import os
    import subprocess
    import sys
    import threading
    import time

    script = tmp_path / "child.py"
    hits, ready = tmp_path / "hits", tmp_path / "ready"
    script.write_text(
        "import signal, sys, time\n"
        f"hits = open({str(hits)!r}, 'a', buffering=1)\n"
        "got = []\n"
        "def on(sig, frame):\n"
        "    hits.write('x\\n'); got.append(1)\n"
        "signal.signal(signal.SIGINT, on)\n"
        f"open({str(ready)!r}, 'w').close()\n"
        "while not got: time.sleep(0.01)\n"
        "time.sleep(0.5)\n"  # a second delivery during cleanup would land here
    )
    real_popen = subprocess.Popen

    def popen(cmd, **kw):
        return real_popen([sys.executable, str(script)], **kw)

    monkeypatch.setattr(runner.subprocess, "Popen", popen)

    def interrupt_parent():
        while not ready.exists():
            time.sleep(0.01)
        os.kill(os.getpid(), signal.SIGINT)

    import signal

    # A process started in the background inherits SIGINT ignored; make the test independent of that.
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    threading.Thread(target=interrupt_parent, daemon=True).start()
    with pytest.raises(KeyboardInterrupt):
        try:
            runner.default_execute(["x"], tmp_path, tmp_path / "log", {})
        finally:
            signal.signal(signal.SIGINT, previous)
    assert hits.read_text().count("x") == 1


@pytest.mark.parametrize(
    "foreign",
    [
        lambda t: {**t, "fabricgym.methodology": "other.experiment"},
        lambda t: {**t, "experiment": "c2"},
        lambda t: {"experiment": "someone-else", "workload": "traffic"},
        lambda t: {"workload": "traffic"},
    ],
)
def test_a_run_of_another_experiment_finishing_mid_step_is_not_the_step_s(setup, results, foreign):
    loaded, target, fake = setup(foreign=foreign)
    assert _run(loaded, target, fake, results) == 0
    events = _events(loaded)
    assert [e["ok"] for e in events if e["event"] == "step"] == [True, True]


def test_two_runs_of_this_experiment_in_one_step_still_fail_beside_a_foreign_one(setup, results):
    loaded, target, fake = setup(runs_per_step=2, foreign=lambda t: {**t, "experiment": "c2"})
    assert _run(loaded, target, fake, results) == 1
    events = _events(loaded)
    (step_event,) = [e for e in events if e["event"] == "step"]
    assert "2 new finished runs" in step_event["reason"]


def test_children_get_the_bootstrap_dir_and_pinned_version(setup, results, monkeypatch):
    from fabricgym._config.installation.api import current
    from fabricgym._config.installation.locate import BOOTSTRAP_ENV
    from fabricgym._config.installation.versions import PINNED_ENV
    from fabricgym._version import __version__

    # Found from the working directory, not the variable: the child is handed the
    # absolute path anyway, because it starts in the experiment's directory.
    bootstrap = Path(os.environ[BOOTSTRAP_ENV])
    monkeypatch.delenv(BOOTSTRAP_ENV)
    monkeypatch.chdir(bootstrap.parent)
    assert current().rule == "cwd"
    loaded, target, fake = setup()
    assert _run(loaded, target, fake, results) == 0
    assert fake.calls
    for _argv, _cwd, env in fake.calls:
        assert env[BOOTSTRAP_ENV] == str(bootstrap.resolve())
        assert env[PINNED_ENV] == __version__
        assert not any("FABRIC_ROOT" in k for k in env)


def test_fabric_root_env_is_gone():
    import fabricgym

    name = "FABRICGYM_" + "FABRIC_ROOT"
    package = Path(fabricgym.__file__).parent
    users = [
        str(p.relative_to(package))
        for p in package.rglob("*")
        if p.is_file()
        and p.suffix in {".py", ".md", ".yaml", ".sh", ".txt"}
        and name in p.read_text(errors="replace")
    ]
    assert users == []


class LevelParams(BaseModel, extra="forbid"):
    values: list[int] = [1]
    repeats: int = 1
    label: str = "x"
    levels: dict | list = []


def _percent_of_range(params, facts):
    """200 W to 400 W: a percentage of that range becomes watts; watts stay as they are."""
    if isinstance(params.levels, dict):
        watts = [200 + 2 * p for p in params.levels["percent_of_range"]]
        return params.model_copy(update={"levels": watts})
    return params


@pytest.fixture
def relative(registry, setup):
    registry._methodologies.clear()
    registry.register(make_methodology(params=LevelParams, resolve=_percent_of_range))
    return lambda **fake: setup("levels={percent_of_range: [0, 100]}", **fake)


def test_first_run_freezes_before_start(relative, results):
    loaded, target, fake = relative()
    assert _run(loaded, target, fake, results) == 0
    path = loaded.directory / "experiment.yaml"
    frozen = yaml.safe_load(path.read_text())
    assert frozen["params"]["levels"] == [200, 400]
    assert frozen["requested"]["levels"] == {"percent_of_range": [0, 100]}
    (start,) = [e for e in _events(loaded) if e["event"] == "start"]
    assert start["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert start["record"] == path.read_text()


def test_second_run_after_freeze_is_not_locked(relative, results, registry):
    loaded, target, fake = relative()
    assert _run(loaded, target, fake, results) == 0
    again = record.load_record(results.parent, "c1", registry=registry)
    assert again.sha256 != loaded.sha256  # the freeze changed the record
    fake.calls.clear()
    assert _run(again, target, fake, results) == 0
    assert [c[0][0] for c in fake.calls] == ["results"]
    assert [e["event"] for e in _events(loaded)].count("start") == 2


def test_edited_record_is_refused(relative, results, registry):
    loaded, target, fake = relative()
    assert _run(loaded, target, fake, results) == 0
    path = loaded.directory / "experiment.yaml"
    path.write_text(path.read_text().replace("label: x", "label: y"))
    edited = record.load_record(results.parent, "c1", registry=registry)
    with pytest.raises(runner.Refused, match=r"experiment 'c1' was edited.*new experiment"):
        runner.prepare(edited, target, results.parent)


def test_record_edited_before_first_run_proceeds(relative, results, registry):
    loaded, target, fake = relative()
    path = loaded.directory / "experiment.yaml"
    path.write_text(path.read_text().replace("label: x", "label: y"))
    edited = record.load_record(results.parent, "c1", registry=registry)
    assert _run(edited, target, fake, results) == 0
    frozen = yaml.safe_load(path.read_text())
    assert frozen["params"]["label"] == "y"
    (start,) = [e for e in _events(loaded) if e["event"] == "start"]
    assert start["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()


def test_problem_on_filled_slot_warns(setup, registry, results):
    registry._methodologies.clear()
    registry.register(make_methodology(validate=lambda p, f: [ex.Problem("x", slot="v-1")]))
    loaded, target, _ = setup()
    add_run(
        results, "2026-10-12T00-00-01", {"experiment": "c1", "sweep.value": 1, "sweep.label": "x"}
    )
    prepared = runner.prepare(loaded, target, results.parent)
    assert prepared.warnings == ["v-1: x (finished run kept)"]


def test_problem_on_pending_slot_refuses(setup, registry, results):
    registry._methodologies.clear()
    registry.register(make_methodology(validate=lambda p, f: [ex.Problem("x", slot="v-1")]))
    loaded, target, _ = setup()
    with pytest.raises(runner.Refused) as refused:
        runner.prepare(loaded, target, results.parent)
    assert refused.value.problems == ["x"]


def test_problem_without_slot_refuses(setup, registry, results):
    registry._methodologies.clear()
    registry.register(make_methodology(validate=lambda p, f: [ex.Problem("x")]))
    loaded, target, _ = setup()
    add_run(
        results, "2026-10-12T00-00-01", {"experiment": "c1", "sweep.value": 1, "sweep.label": "x"}
    )
    with pytest.raises(runner.Refused) as refused:
        runner.prepare(loaded, target, results.parent)
    assert refused.value.problems == ["x"]


def test_a_validate_that_returns_text_is_a_refusal_naming_the_methodology(setup, registry, results):
    registry._methodologies.clear()
    registry.register(make_methodology(validate=lambda p, f: ["too hot"]))
    loaded, target, _ = setup()
    with pytest.raises(runner.Refused, match=r"methodology test\.sweep: validate .*'too hot'"):
        runner.prepare(loaded, target, results.parent)


def test_warnings_are_logged_after_facts(setup, registry, results):
    registry._methodologies.clear()
    registry.register(make_methodology(validate=lambda p, f: [ex.Problem("x", slot="v-1")]))
    loaded, target, fake = setup()
    add_run(
        results, "2026-10-12T00-00-01", {"experiment": "c1", "sweep.value": 1, "sweep.label": "x"}
    )
    assert _run(loaded, target, fake, results) == 0
    names = [e["event"] for e in _events(loaded)]
    assert names[:3] == ["start", "facts", "validate"]
    assert _events(loaded)[2]["warnings"] == ["v-1: x (finished run kept)"]


def test_every_plan_call_appends_a_plan_event(setup, registry, results):
    from fabricgym import reporting

    def search(p, f, done):
        n = len(done)
        steps = tuple(
            ex.Step(
                f"try-{i}",
                reporting.Slot(f"v-{i}", "", "pick", (i,)),
                {"sweep.value": str(i), "sweep.label": "x"},
                ex.RegisteredWorkload("traffic"),
            )
            for i in range(min(n + 1, 2))
        )
        return ex.Next(steps, complete=n >= 2)

    registry._methodologies.clear()
    registry.register(make_methodology(plan=search))
    loaded, target, fake = setup()
    assert _run(loaded, target, fake, results) == 0
    plans = [e for e in _events(loaded) if e["event"] == "plan"]
    assert [p["complete"] for p in plans] == [False, False, True]
    assert plans[-1]["slots"] == ["v-0", "v-1"] and plans[-1]["key"] == "sweep|x"


def test_validation_failure_on_first_run_does_not_freeze(registry, write_record, results):
    registry._methodologies.clear()
    registry.register(
        make_methodology(
            params=LevelParams,
            resolve=_percent_of_range,
            validate=lambda p, f: [ex.Problem("400 W is above this board's ceiling")],
        )
    )
    loaded = write_record("levels={percent_of_range: [0, 100]}")
    path = loaded.directory / "experiment.yaml"
    before = path.read_bytes()
    target = ex.Target("clos@lab", deployed_two_hosts(), loaded.directory, runner=lambda *a: "")
    with pytest.raises(runner.Refused, match="ceiling"):
        runner.prepare(loaded, target, results.parent)
    assert path.read_bytes() == before
    assert EventLog(_journal(loaded)).first_start_sha256() is None
