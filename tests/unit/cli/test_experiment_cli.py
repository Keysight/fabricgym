import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from fabricgym import methodologies as ex
from fabricgym._cli import experiment as cli
from fabricgym._cli.experiment import experiment_app, methodology_app
from fabricgym._methodologies import record, runner
from fabricgym._methodologies import registry as registry_mod
from tests.unit.methodologies.conftest import add_run, make_methodology
from tests.unit.methodologies.fixtures import deployed_two_hosts
from tests.unit.methodologies.helpers import FakeFabricgym

pytestmark = pytest.mark.unit
cli_runner = CliRunner()
REAL_BUILD_TARGET = cli.build_target
CREATE = ["--name", "c1", "--target", "clos@lab", "--param", "values=[1, 2]"]


@pytest.fixture
def installed(monkeypatch, tmp_path):
    """One methodology installed, a fixed results root, and a target over a fake fabric."""
    reg = registry_mod.default_methodology_registry
    saved = dict(reg._methodologies)
    reg._methodologies.clear()
    reg.register(make_methodology())
    monkeypatch.setattr(registry_mod, "discover", lambda *a, **k: None)
    monkeypatch.setattr(cli, "discover", lambda *a, **k: None)
    root = tmp_path / "results"
    (root / "runs").mkdir(parents=True)
    monkeypatch.setattr(cli, "results_root", lambda: root)
    monkeypatch.setattr(
        cli,
        "build_target",
        lambda loaded: ex.Target(
            "clos@lab", deployed_two_hosts(), loaded.directory, runner=lambda *a: ""
        ),
    )
    yield root
    reg._methodologies.clear()
    reg._methodologies.update(saved)


def _install(**kw):
    reg = registry_mod.default_methodology_registry
    reg._methodologies.clear()
    reg.register(make_methodology(**kw))


def _create(root: Path, *flags: str, name: str = "c1", target: str = "clos@lab"):
    """Experiment `name` in `root`, as `experiment create` writes it."""
    built = record.build_record(
        "test.sweep",
        name=name,
        target=target,
        param_flags=flags or ("values=[1, 2]",),
        root=root,
        cwd=root.parent,
        registry=registry_mod.default_methodology_registry,
    )
    return record.write_record(built)


def _tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()} | {
        str(p.relative_to(root)) + "/": b"" for p in root.rglob("*") if p.is_dir()
    }


def _events(root: Path, name: str = "c1") -> list[dict]:
    path = root / "experiments" / name / "experiment.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def _ran_one(installed):
    add_run(
        installed / "runs",
        "2026-10-12T00-00-01",
        {"experiment": "c1", "sweep.value": "1", "sweep.label": "x"},
    )


def test_list_shows_installed_methodologies(installed):
    result = cli_runner.invoke(methodology_app, ["list"])
    assert result.exit_code == 0, result.output
    assert "test.sweep" in result.output and "Sweep" in result.output


def test_create_writes_record_and_plan_event(installed):
    result = cli_runner.invoke(experiment_app, ["create", "test.sweep", *CREATE])
    assert result.exit_code == 0, result.output
    loaded = record.load_record(installed, "c1", registry=registry_mod.default_methodology_registry)
    assert loaded.record.target == "clos@lab" and loaded.params.values == [1, 2]
    (plan,) = _events(installed)
    assert plan["event"] == "plan"
    assert (plan["slots"], plan["complete"], plan["key"]) == (["v-1", "v-2"], True, "sweep|x")
    assert "v-1-1" in result.stdout and "v-2-1" in result.stdout
    assert result.stdout.endswith(f"results: {installed}\n")


def test_create_reads_impairments_file(installed, tmp_path):
    cap = {
        "name": "cap",
        "kind": "clab-rate",
        "target": {"node": "l1", "interface": "eth3"},
        "params": {"rate": "1gbit"},
        "trigger": {"anchor": {"kind": "run_start"}, "tolerance": 1.0},
    }
    file = tmp_path / "imp.yaml"
    file.write_text(yaml.safe_dump({"impairments": [cap]}))
    result = cli_runner.invoke(
        experiment_app, ["create", "test.sweep", *CREATE, "--impairments", str(file)]
    )
    assert result.exit_code == 0, result.output
    loaded = record.load_record(installed, "c1", registry=registry_mod.default_methodology_registry)
    assert loaded.record.impairments == [cap]


@pytest.mark.parametrize("body", ["other: []\n", "impairments: nope\n", "[]\n"])
def test_create_refuses_an_impairments_file_without_the_key(installed, tmp_path, body):
    file = tmp_path / "imp.yaml"
    file.write_text(body)
    result = cli_runner.invoke(
        experiment_app, ["create", "test.sweep", *CREATE, "--impairments", str(file)]
    )
    assert result.exit_code == 2
    assert "--impairments" in result.stderr and "`impairments` list" in result.stderr
    assert not (installed / "experiments").exists()


def test_create_failure_keeps_record_by_default(installed):
    _install(validate=lambda p, f: [ex.Problem("values must be positive")])
    result = cli_runner.invoke(experiment_app, ["create", "test.sweep", *CREATE])
    assert result.exit_code == 2
    assert "error: values must be positive" in result.stderr
    directory = installed / "experiments" / "c1"
    assert (directory / "experiment.yaml").is_file()
    assert not (directory / "experiment.jsonl").exists()
    assert "fabricgym experiment validate c1" in result.stderr


def test_discard_on_failure_writes_nothing(installed):
    _install(validate=lambda p, f: [ex.Problem("values must be positive")])
    before = _tree(installed)
    result = cli_runner.invoke(
        experiment_app, ["create", "test.sweep", *CREATE, "--discard-on-failure"]
    )
    assert result.exit_code == 2
    assert "values must be positive" in result.stderr
    assert _tree(installed) == before


def test_create_refuses_an_existing_name(installed):
    _create(installed)
    before = _tree(installed)
    result = cli_runner.invoke(experiment_app, ["create", "test.sweep", *CREATE])
    assert result.exit_code == 2
    assert "experiment 'c1' already exists" in result.stderr
    assert _tree(installed) == before


def test_create_refuses_a_bad_parameter_naming_its_path(installed):
    result = cli_runner.invoke(
        experiment_app, ["create", "test.sweep", *CREATE, "--param", "repeats=x"]
    )
    assert result.exit_code == 2
    assert "params.repeats" in result.stderr
    assert not (installed / "experiments").exists()


def test_check_never_discovers(installed):
    def boom(*a, **k):
        raise AssertionError("discover must not run in check")

    _install(discover=boom)
    _create(installed)
    before = _tree(installed)
    result = cli_runner.invoke(experiment_app, ["check", "c1"])
    assert result.exit_code == 0, result.output
    assert "ok: test.sweep / c1 on clos@lab" in result.stdout
    assert _tree(installed) == before


def test_check_refuses_requirements_with_exit_2(installed):
    _install(requires=lambda p, t: ["needs a spine"])
    _create(installed)
    result = cli_runner.invoke(experiment_app, ["check", "c1"])
    assert result.exit_code == 2
    assert "needs a spine" in result.output


def test_check_a_record_naming_an_uninstalled_methodology_exit_2(installed):
    loaded = _create(installed)
    path = loaded.directory / "experiment.yaml"
    path.write_text(path.read_text().replace("test.sweep", "no.such"))
    result = cli_runner.invoke(experiment_app, ["check", "c1"])
    assert result.exit_code == 2
    assert "no.such" in result.output and "test.sweep" in result.output


def test_validate_table_and_json(installed):
    _ran_one(installed)
    _create(installed)
    text = cli_runner.invoke(experiment_app, ["validate", "c1"])
    assert text.exit_code == 0, text.output
    assert "v-1-1" in text.stdout and "v-2-1" in text.stdout
    assert "complete" in text.stdout
    assert f"results: {installed}\n" in text.stdout
    result = cli_runner.invoke(experiment_app, ["validate", "c1", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["methodology"] == "test.sweep" and data["experiment"] == "c1"
    assert data["complete"] is True
    assert data["results_root"] == str(installed)
    assert [s["name"] for s in data["steps"]] == ["v-1-1", "v-2-1"]
    assert data["steps"][0] == {
        "name": "v-1-1",
        "slot": "v-1",
        "label": "Value 1",
        "run_id": "2026-10-12T00-00-01",
        "pending": False,
    }
    assert data["steps"][1]["run_id"] is None and data["steps"][1]["pending"] is True
    assert data["warnings"] == []
    assert data["params_schema"] == make_methodology().params.model_json_schema()


def test_validate_appends_a_plan_event_each_time(installed):
    _create(installed)
    for _ in range(2):
        assert cli_runner.invoke(experiment_app, ["validate", "c1"]).exit_code == 0
    assert [e["event"] for e in _events(installed)] == ["plan", "plan"]


def test_validate_json_has_warnings_key(installed):
    _install(validate=lambda p, f: [ex.Problem("x", slot="v-1")])
    _ran_one(installed)
    _create(installed)
    result = cli_runner.invoke(experiment_app, ["validate", "c1", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["warnings"] == ["v-1: x (finished run kept)"]
    text = cli_runner.invoke(experiment_app, ["validate", "c1"])
    assert text.exit_code == 0, text.output
    assert "warning: v-1: x (finished run kept)\n" in text.stderr


def test_validate_problem_exit_2(installed):
    _install(validate=lambda p, f: [ex.Problem("values must be positive")])
    _create(installed)
    result = cli_runner.invoke(experiment_app, ["validate", "c1"])
    assert result.exit_code == 2
    assert "values must be positive" in result.output
    assert not (installed / "experiments" / "c1" / "experiment.jsonl").exists()


def test_validate_refuses_a_record_edited_after_its_first_run(installed):
    loaded = _create(installed)
    log = loaded.directory / "experiment.jsonl"
    log.write_text(json.dumps({"event": "start", "sha256": loaded.sha256}) + "\n")
    path = loaded.directory / "experiment.yaml"
    path.write_text(path.read_text().replace("label: x", "label: y"))
    result = cli_runner.invoke(experiment_app, ["validate", "c1"])
    assert result.exit_code == 2
    assert "experiment 'c1' was edited after its first run" in result.stderr


@pytest.mark.parametrize("command", ["check", "validate"])
def test_dry_run_validate_writes_nothing(installed, command):
    before = _tree(installed)
    result = cli_runner.invoke(experiment_app, [command, "test.sweep", "--dry-run", *CREATE])
    assert result.exit_code == 0, result.output
    assert _tree(installed) == before
    if command == "validate":
        assert "v-1-1" in result.stdout and f"results: {installed}\n" in result.stdout


@pytest.mark.parametrize("command", ["check", "validate"])
def test_dry_run_refuses_existing_name(installed, command):
    _create(installed, "values=[7]")
    before = _tree(installed)
    result = cli_runner.invoke(experiment_app, [command, "test.sweep", "--dry-run", *CREATE])
    assert result.exit_code == 2
    assert "experiment 'c1' already exists" in result.stderr
    assert "v-7" not in result.output  # not a preview of the existing record
    assert _tree(installed) == before


def test_dry_run_needs_name_and_target(installed):
    result = cli_runner.invoke(experiment_app, ["validate", "test.sweep", "--dry-run"])
    assert result.exit_code == 2
    assert "--dry-run needs --name and --target" in result.stderr


def test_create_options_without_dry_run_are_refused(installed):
    _create(installed)
    result = cli_runner.invoke(experiment_app, ["validate", "c1", "--param", "values=[3]"])
    assert result.exit_code == 2
    assert "--param" in result.stderr and "--dry-run" in result.stderr


def _raises(*a):
    raise RuntimeError("plugin bug")


@pytest.mark.parametrize(
    "command, hook, named",
    [
        ("check", "requires", "requires raised: plugin bug"),
        ("validate", "requires", "requires raised: plugin bug"),
        ("validate", "resolve", "resolve raised: plugin bug"),
        ("validate", "validate", "validate raised: plugin bug"),
        ("validate", "key", "key raised: plugin bug"),
        ("validate", "plan", "plan raised: plugin bug"),
        ("run", "validate", "validate raised: plugin bug"),
    ],
)
def test_a_methodology_that_raises_is_a_refusal_not_a_traceback(installed, command, hook, named):
    _install(**{hook: _raises})
    _create(installed)
    result = cli_runner.invoke(experiment_app, [command, "c1"])
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)  # typer.Exit, not the RuntimeError
    assert "methodology test.sweep: " + named in result.output


def test_run_unknown_name_exits_2_with_create_hint(installed):
    result = cli_runner.invoke(experiment_app, ["run", "nope"])
    assert result.exit_code == 2
    assert f"no experiment 'nope' in {installed}" in result.stderr
    assert "fabricgym experiment create" in result.stderr


def test_run_takes_no_plan_file(installed, tmp_path):
    (tmp_path / "some.yaml").write_text("methodology: test.sweep\n")
    result = cli_runner.invoke(experiment_app, ["run", "some.yaml"])
    assert result.exit_code == 2
    assert "no experiment 'some.yaml'" in result.stderr


def test_run_has_no_out_option(installed):
    _create(installed)
    result = cli_runner.invoke(experiment_app, ["run", "c1", "--out", "x"])
    assert result.exit_code == 2
    assert "--out" in result.output


def test_run_end_to_end_with_fake_children(installed, monkeypatch):
    _create(installed)
    fake = FakeFabricgym(installed / "runs")
    monkeypatch.setattr(runner, "default_execute", fake)
    result = cli_runner.invoke(experiment_app, ["run", "c1"])
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith(f"results: {installed}\n")
    start = _events(installed)[0]
    assert (
        start["event"] == "start"
        and start["methodology"] == "test.sweep"
        and start["experiment"] == "c1"
        and start["results_root"] == str(installed)
    )
    assert [c[0][0] for c in fake.calls].count("run") == 2


def test_run_on_failure_continue(installed, monkeypatch):
    _create(installed)
    fake = FakeFabricgym(installed / "runs", rc=3)
    monkeypatch.setattr(runner, "default_execute", fake)
    result = cli_runner.invoke(experiment_app, ["run", "c1", "--on-failure", "continue"])
    assert result.exit_code == 1, result.output
    assert [c[0][0] for c in fake.calls].count("run") == 2
    stopped = FakeFabricgym(installed / "runs", rc=3)
    monkeypatch.setattr(runner, "default_execute", stopped)
    assert cli_runner.invoke(experiment_app, ["run", "c1"]).exit_code == 1
    assert [c[0][0] for c in stopped.calls].count("run") == 1
    bad = cli_runner.invoke(experiment_app, ["run", "c1", "--on-failure", "retry"])
    assert bad.exit_code == 2


def test_run_prints_warnings_on_stderr(installed, monkeypatch):
    _install(validate=lambda p, f: [ex.Problem("x", slot="v-1")])
    _ran_one(installed)
    _create(installed)
    monkeypatch.setattr(runner, "default_execute", FakeFabricgym(installed / "runs"))
    result = cli_runner.invoke(experiment_app, ["run", "c1"])
    assert result.exit_code == 0, result.output
    assert "warning: v-1: x (finished run kept)\n" in result.stderr


def test_run_hands_children_the_results_root(installed, tmp_path, monkeypatch):
    """FABRICGYM_RESULTS_ROOT names the root: children get it unchanged, and the experiment
    directory goes beside runs/ even before the first run makes runs/."""
    from fabricgym._methodologies import done

    root = tmp_path / "fresh"
    monkeypatch.setattr(cli, "results_root", done.results_root)
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(root))
    assert cli_runner.invoke(experiment_app, ["create", "test.sweep", *CREATE]).exit_code == 0
    fake = FakeFabricgym(root / "runs")

    def execute(argv, cwd, log, env):
        (root / "runs").mkdir(exist_ok=True)  # as the child's `fabricgym run` would
        return fake(argv, cwd, log, env)

    monkeypatch.setattr(runner, "default_execute", execute)
    result = cli_runner.invoke(experiment_app, ["run", "c1"])
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith(f"results: {root}\n")
    envs = [env for argv, _cwd, env in fake.calls if argv[0] == "run"]
    assert envs and all(env["FABRICGYM_RESULTS_ROOT"] == str(root) for env in envs)
    assert (root / "experiments" / "c1" / "experiment.jsonl").is_file()


def test_children_are_given_absolute_paths_in_the_experiment_directory(
    installed, tmp_path, monkeypatch
):
    from fabricgym import reporting

    imp = {"name": "cap", "kind": "gpu-power-cap", "target": {"hosts": ["h1"]}}
    imp["params"] = {"power_limit_w": 200}
    slot = reporting.Slot("v-1", "", "pick", ())
    tags = {"sweep.value": "1", "sweep.label": "x"}
    steps = (
        ex.Step("w", slot, tags, ex.RegisteredWorkload("traffic"), (imp,)),
        ex.Step(
            "t",
            reporting.Slot("v-2", "", "pick", ()),
            {**tags, "sweep.value": "2"},
            ex.CallbackWorkload("go"),
        ),
    )
    _install(
        callback_workloads={"go": lambda c, a: None}, plan=lambda p, f, d: ex.Next(steps, True)
    )
    _create(installed)
    fake = FakeFabricgym(installed / "runs")
    named: list[Path] = []
    cwds: set[Path] = set()

    def child(argv, cwd, log, env):
        cwds.add(cwd)

        def at(flag):  # a path the child is given, as the child (in cwd) opens it
            path = cwd / argv[argv.index(flag) + 1]
            named.append(path)
            return path

        if (
            argv[0] == "experiment"
        ):  # a callback-workload step: write its run as the step child would
            assert argv[:4] == ["experiment", "step", "c1", "t"]
            spec = json.loads(at("--spec").read_text())
            run_tags = {**spec["tags"], "experiment": "c1", "fabricgym.methodology": "test.sweep"}
            fake.n += 1
            add_run(fake.root, f"2026-10-13T00-00-{fake.n:02d}", run_tags)
            log.write_text("")
            return 0
        if argv[0] == "run":
            assert at("--impairments").is_file()
        if argv[0] == "results":
            at("-o")
        return fake(argv, cwd, log, env)

    monkeypatch.setattr(runner, "default_execute", child)
    operator = tmp_path / "operator"
    operator.mkdir()
    monkeypatch.chdir(operator)
    result = cli_runner.invoke(experiment_app, ["run", "c1"])
    assert result.exit_code == 0, result.output
    directory = installed / "experiments" / "c1"
    assert cwds == {directory}
    assert named == [
        directory / "impairments" / "w.yaml",
        directory / "steps" / "t.json",
        directory / "reports",
    ]
    assert not (operator / "logs").exists()


def test_step_loads_the_record_by_name(installed, tmp_path, monkeypatch):
    from fabricgym._methodologies import step as step_mod

    _create(installed)
    seen = []
    monkeypatch.setattr(
        step_mod,
        "run_step",
        lambda loaded, target, spec, **kw: seen.append((loaded.name, spec)) or 0,
    )
    monkeypatch.setattr(
        "fabricgym._infrastructure.telemetry.factory.create_telemetry_manager",
        lambda *a, **k: object(),
    )
    spec = tmp_path / "spec.json"
    result = cli_runner.invoke(experiment_app, ["step", "c1", "s1", "--spec", str(spec)])
    assert result.exit_code == 0, result.output
    assert seen == [("c1", spec)]


def test_build_target_refuses_a_bound_fabric(monkeypatch, installed):
    from fabricgym._cli import run as run_cli

    loaded = _create(installed)
    monkeypatch.setattr(run_cli, "resolve_run_topology", lambda label: Path("bound.yaml"))
    monkeypatch.setattr("fabricgym._cli.run_execution.detect_topology_type", lambda p: "bound")
    with pytest.raises(runner.Refused, match="deploy it first"):
        REAL_BUILD_TARGET(loaded)


def test_label_resolves_with_the_lab_outside_the_workspace(monkeypatch, tmp_path, installed):
    """The lab lives outside the workspace; the record's label resolves through the
    installation, for the operator and for a step's child started in the experiment's
    directory."""
    import os

    from fabricgym._config.installation.api import _reset_current_cache, current
    from fabricgym._config.installation.locate import BOOTSTRAP_ENV

    lab, operator = tmp_path / "lab-a", tmp_path / "operator"
    (lab / "fabric" / "deployed").mkdir(parents=True)
    operator.mkdir()
    (current().workspace / "config" / "labs.yaml").write_text(f"lab_dirs:\n  - {lab}\n")
    deployed_two_hosts().save_yaml(lab / "fabric" / "deployed" / "clos.yaml")
    monkeypatch.chdir(operator)
    loaded = _create(installed, target="clos")

    assert REAL_BUILD_TARGET(loaded).lab_dir == lab

    child_env = runner._env(installed)
    monkeypatch.delenv(BOOTSTRAP_ENV)
    for key, value in child_env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.chdir(loaded.directory)
    _reset_current_cache()
    assert os.environ[BOOTSTRAP_ENV] == str(current().bootstrap_dir)
    assert REAL_BUILD_TARGET(loaded).lab_dir == lab


def test_library_target_names_the_workspace_as_its_lab_with_several_labs(tmp_path, installed):
    """A target from the library, with several labs configured: its lab dir is the
    workspace root, so a callback-workload step's impairment ledger has somewhere to go."""
    from fabricgym._config.installation.api import current

    workspace = current().workspace
    lab_a, lab_b = tmp_path / "lab-a", tmp_path / "lab-b"
    for lab in (lab_a, lab_b):
        (lab / "fabric").mkdir(parents=True)
    (workspace / "config" / "labs.yaml").write_text(f"lab_dirs:\n  - {lab_a}\n  - {lab_b}\n")
    (workspace / "fabric" / "deployed").mkdir(parents=True, exist_ok=True)
    deployed_two_hosts().save_yaml(workspace / "fabric" / "deployed" / "clos.yaml")
    loaded = _create(installed, target="clos")

    assert REAL_BUILD_TARGET(loaded).lab_dir == workspace


@pytest.mark.parametrize(
    "argv",
    [
        ["experiment", "step", "c1", "v-1-1", "--spec", "SPEC"],
        ["run", "traffic", "--topology", "localhost"],
    ],
)
def test_child_with_a_different_version_fails_with_exact_message(
    argv, installed, tmp_path, monkeypatch
):
    from fabricgym._cli import run_execution
    from fabricgym._cli.main import app
    from fabricgym._config.installation.versions import PINNED_ENV
    from fabricgym._version import __version__

    _create(installed)
    called: list[object] = []
    monkeypatch.setattr(cli, "build_target", lambda loaded: called.append(loaded))
    monkeypatch.setattr(run_execution, "execute_workload", lambda **kw: called.append(kw))
    monkeypatch.setenv("FABRICGYM_DISABLE_COMPLETION_CHECK", "1")
    monkeypatch.setenv(PINNED_ENV, "0.0.1")
    spec = tmp_path / "spec.json"
    spec.write_text("{}")
    args = [{"SPEC": str(spec)}.get(a, a) for a in argv]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 1, result.output
    assert result.output == (
        f"fabricgym was upgraded during this run (0.0.1 to {__version__}); stopping. "
        "Re-run to continue on the new version.\n"
    )
    assert called == []


def test_run_holds_a_shared_lock_so_refresh_is_deferred(installed, monkeypatch):
    from fabricgym import installation
    from fabricgym._config.installation import reconcile
    from fabricgym._config.installation.api import current
    from fabricgym._config.installation.locks import InstallLock, RunLock

    _create(installed)
    inst = current()
    fake = FakeFabricgym(installed / "runs")
    seen: list[tuple[str | None, list[str]]] = []

    def child(argv, cwd, log, env):
        # Another terminal refreshing while a step runs: it must defer, not wait.
        notices: list[installation.Notice] = []
        remove = installation.add_sink(notices.append)
        try:
            reconcile.reconcile(inst.bootstrap_dir, inst.workspace, inst.record, force=True)
        finally:
            remove()
        deferred = [n.message for n in notices if n.kind == "refresh-deferred"]
        seen.append((RunLock(inst.bootstrap_dir).holder(), deferred))
        return fake(argv, cwd, log, env)

    monkeypatch.setattr(runner, "default_execute", child)
    result = cli_runner.invoke(experiment_app, ["run", "c1"])
    assert result.exit_code == 0, result.output
    # two steps and the report, each while the experiment holds both locks
    assert seen == [("c1", ["refresh deferred, run c1 in progress"])] * 3
    assert RunLock(inst.bootstrap_dir).holder() is None
    lock = InstallLock(inst.bootstrap_dir)
    assert lock.try_exclusive()
    lock.release()


def test_second_top_level_run_is_refused_but_children_are_not(installed, monkeypatch):
    from fabricgym._config.installation.api import current
    from fabricgym._config.installation.locks import RunLock
    from fabricgym._config.installation.versions import PINNED_ENV
    from fabricgym._version import __version__

    _create(installed)
    bootstrap = current().bootstrap_dir
    fake = FakeFabricgym(installed / "runs")
    monkeypatch.setattr(runner, "default_execute", fake)
    with RunLock(bootstrap, "first"):
        refused = cli_runner.invoke(experiment_app, ["run", "c1"])
        assert refused.exit_code == 1, refused.output
        assert (
            "Run first is in progress; wait for it to finish before starting another."
            in refused.output
        )
        assert fake.calls == []

        monkeypatch.setenv(PINNED_ENV, __version__)  # a process the first run started
        child = cli_runner.invoke(experiment_app, ["run", "c1"])
        assert child.exit_code == 0, child.output
        assert fake.calls
        assert RunLock(bootstrap).holder() == "first"


def test_build_target_passes_a_stored_target_path_as_it_is(monkeypatch, tmp_path, installed):
    from fabricgym._cli import run as run_cli

    labs, operator = tmp_path / "labs", tmp_path / "operator"
    labs.mkdir()
    operator.mkdir()
    (labs / "deployed.yaml").write_text("")
    monkeypatch.chdir(labs)
    loaded = record.write_record(
        record.build_record(
            "test.sweep",
            name="c1",
            target="deployed.yaml",
            param_flags=["values=[1]"],
            root=installed,
            cwd=labs,
            registry=registry_mod.default_methodology_registry,
        )
    )
    assert loaded.record.target == str(labs / "deployed.yaml")
    seen: list[str] = []

    def resolve(label):
        seen.append(str(label))
        return Path("bound.yaml")

    monkeypatch.setattr(run_cli, "resolve_run_topology", resolve)
    monkeypatch.setattr("fabricgym._cli.run_execution.detect_topology_type", lambda p: "bound")
    monkeypatch.chdir(operator)
    with pytest.raises(runner.Refused):
        REAL_BUILD_TARGET(loaded)
    assert seen == [str(labs / "deployed.yaml")]


def test_create_with_a_preset(installed):
    cap = {
        "name": "cap",
        "kind": "clab-rate",
        "target": {"node": "l1", "interface": "eth3"},
        "params": {"rate": "1gbit"},
        "trigger": {"anchor": {"kind": "run_start"}, "tolerance": 1.0},
    }
    _install(presets=(ex.Preset("demo", "A demo", "d", {"values": [5, 6]}, (cap,)),))
    result = cli_runner.invoke(
        experiment_app,
        ["create", "test.sweep", "--name", "c1", "--target", "clos@lab", "--preset", "demo"],
    )
    assert result.exit_code == 0, result.output
    loaded = record.load_record(installed, "c1", registry=registry_mod.default_methodology_registry)
    assert loaded.record.preset == "demo"
    assert loaded.record.params["values"] == [5, 6]
    assert loaded.record.impairments == [cap]


def test_create_with_an_unknown_preset_is_refused(installed):
    result = cli_runner.invoke(
        experiment_app, ["create", "test.sweep", *CREATE, "--preset", "nope"]
    )
    assert result.exit_code == 2
    assert "--preset nope" in result.stderr and "it has none" in result.stderr
    assert not (installed / "experiments").exists()


def test_methodology_list_puts_presets_under_their_methodology(installed):
    reg = registry_mod.default_methodology_registry
    reg._methodologies.clear()
    reg.register(make_methodology(id="test.a", presets=(ex.Preset("demo", "A demo", "d"),)))
    reg.register(make_methodology(id="test.b", presets=(ex.Preset("demo", "B demo", "d"),)))
    result = cli_runner.invoke(methodology_app, ["list"])
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert [ln.split()[0] if not ln.startswith(" ") else ln for ln in lines] == [
        "test.a",
        "  preset demo: A demo",
        "test.b",
        "  preset demo: B demo",
    ]


def test_validate_dry_run_with_a_preset_shows_its_steps_and_writes_nothing(installed):
    _install(presets=(ex.Preset("demo", "A demo", "d", {"values": [5, 6]}),))
    before = _tree(installed)
    result = cli_runner.invoke(
        experiment_app,
        [
            "validate",
            "test.sweep",
            "--dry-run",
            "--name",
            "c1",
            "--target",
            "clos@lab",
            "--preset",
            "demo",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "v-5-1" in result.stdout and "v-6-1" in result.stdout
    assert _tree(installed) == before


def test_check_dry_run_reads_an_impairments_file(installed, tmp_path):
    cap = {
        "name": "cap",
        "kind": "clab-rate",
        "target": {"node": "l1", "interface": "eth3"},
        "params": {"rate": "1gbit"},
        "trigger": {"anchor": {"kind": "run_start"}, "tolerance": 1.0},
    }
    file = tmp_path / "imp.yaml"
    file.write_text(yaml.safe_dump({"impairments": [cap]}))
    before = _tree(installed)
    result = cli_runner.invoke(
        experiment_app, ["check", "test.sweep", "--dry-run", *CREATE, "--impairments", str(file)]
    )
    assert result.exit_code == 0, result.output
    assert _tree(installed) == before
    file.write_text(yaml.safe_dump({"impairments": [{**cap, "kind": "nope"}]}))
    bad = cli_runner.invoke(
        experiment_app, ["check", "test.sweep", "--dry-run", *CREATE, "--impairments", str(file)]
    )
    assert bad.exit_code == 2 and "nope" in bad.stderr


def test_create_says_where_the_record_is_and_that_it_can_be_edited(installed):
    result = cli_runner.invoke(experiment_app, ["create", "test.sweep", *CREATE])
    assert result.exit_code == 0, result.output
    path = installed / "experiments" / "c1" / "experiment.yaml"
    assert f"record: {path}" in result.stdout
    assert "edit it before the first `run`" in result.stdout
    assert "fabricgym experiment validate c1" in result.stdout


_CAP = {
    "name": "cap",
    "kind": "clab-rate",
    "target": {"node": "l1", "interface": "eth3"},
    "params": {"rate": "1gbit"},
    "trigger": {"anchor": {"kind": "run_start"}, "tolerance": 1.0},
}


def test_methodology_show_prints_defaults_and_each_preset(installed, monkeypatch):
    _install(
        presets=(
            ex.Preset(
                "demo", "A demo", "What it does.", {"values": [5, 6]}, (_CAP,), "examples/f.yaml"
            ),
        )
    )
    monkeypatch.setattr(cli, "methodology_source", lambda id: Path("/src/defn.py"))
    result = cli_runner.invoke(methodology_app, ["show", "test.sweep"])
    assert result.exit_code == 0, result.output
    out = result.stdout
    assert out.startswith("test.sweep  Sweep")
    assert "defined in: /src/defn.py" in out
    shown = yaml.safe_load(out[out.index("required:") :])
    assert shown["required"] == ["values"]
    assert shown["defaults"] == {"repeats": 1, "label": "x"}
    (demo,) = shown["presets"]
    assert demo == {
        "name": "demo",
        "title": "A demo",
        "description": "What it does.",
        "fabric": "examples/f.yaml",
        "params": {"values": [5, 6]},
        "impairments": [_CAP],
    }


def test_methodology_show_json(installed, monkeypatch):
    _install(presets=(ex.Preset("demo", "A demo", "d", {"values": [5]}),))
    monkeypatch.setattr(cli, "methodology_source", lambda id: None)
    result = cli_runner.invoke(methodology_app, ["show", "test.sweep", "--json"])
    assert result.exit_code == 0, result.output
    shown = json.loads(result.stdout)
    assert (shown["id"], shown["title"], shown["source"]) == ("test.sweep", "Sweep", None)
    assert (shown["required"], shown["defaults"]) == (["values"], {"repeats": 1, "label": "x"})
    assert shown["presets"][0]["params"] == {"values": [5]}
    assert shown["presets"][0]["impairments"] == [] and shown["presets"][0]["fabric"] is None


def test_methodology_show_refuses_an_unknown_id(installed):
    result = cli_runner.invoke(methodology_app, ["show", "nope"])
    assert result.exit_code == 2
    assert "no methodology 'nope'" in result.stderr and "test.sweep" in result.stderr
