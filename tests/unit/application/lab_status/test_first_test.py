"""`lab_status` first test: the workloads that fit a pipeline's shape, and which are ready."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from fabricgym._application.lab_status.first_test import missing_options, smoke_argv
from fabricgym._cli.run import _shared_params, build_run_app, run_app
from fabricgym._domain.workloads.registry import (
    WorkloadDefinition,
    WorkloadParam,
    WorkloadRegistry,
    default_registry,
)
from tests.unit.application.lab_status.conftest import edit_yaml, write_deployed
from tests.unit.application.lab_status.helpers import fit, fits, lab_status

pytestmark = pytest.mark.unit
runner = CliRunner()

_CLAB_BOUND = (
    "name: lab1\ntemplate: point_to_point\nparams: {}\nplatform: containerlab\n"
    "nodes: []\nlinks: []\n"
)

NEEDS_CONFIG = WorkloadDefinition(
    vendor="acme",
    name="needscfg",
    description="A workload whose run needs --config.",
    provides=[],
    params=[WorkloadParam(name="config", type=str, default=..., help="Its config.")],
    runner_factory=lambda ctx: None,  # type: ignore[arg-type,return-value]
)


def _register(monkeypatch, defn: WorkloadDefinition) -> str:
    from fabricgym._application.lab_status import first_test

    real = first_test._registry

    def _registry() -> WorkloadRegistry:
        reg = real()
        reg.register(defn)
        return reg

    monkeypatch.setattr(first_test, "_registry", _registry)
    return defn.qualified_name


@pytest.fixture
def needs_config_workload(monkeypatch) -> str:
    """Register a Linux-host workload with a required ``config`` option and no preset."""
    return _register(monkeypatch, NEEDS_CONFIG)


def test_traffic_fits_linux_hosts_not_a_chassis(clab_min, tgen_partial):
    assert "fabricgym.traffic" in fits(clab_min) and "fabricgym.traffic" not in fits(tgen_partial)


def _as_chassis_lab(lab: Path, kind: str, where: str = "physical-l2") -> None:
    edit_yaml(
        lab / "fabric/sites/tgen1.yaml",
        lambda d: (d["inventory"]["chassis"].update(kind=kind), d.update(where=where)),
    )


def test_traffic_generator_drive_fits_a_chassis_lab(tgen_partial, any_tgen_workload):
    _as_chassis_lab(tgen_partial, "keysight-aresone")
    assert any_tgen_workload in fits(tgen_partial)


def test_traffic_generator_drive_does_not_fit_linux_hosts(clab_min, any_tgen_workload):
    assert any_tgen_workload not in fits(clab_min)


def test_traffic_generator_drive_respects_platforms(tgen_partial, any_tgen_workload):
    _as_chassis_lab(tgen_partial, "keysight-aresone", where="containerlab")
    assert any_tgen_workload not in fits(tgen_partial)


def test_traffic_generator_drive_does_not_fit_an_unknown_chassis(tgen_partial, any_tgen_workload):
    """Only a registered emulator NOS is a traffic generator; `tgen-x` is not one."""
    assert any_tgen_workload not in fits(tgen_partial)


def test_traffic_fits_physical_linux_hosts(physical_complete):
    assert "fabricgym.traffic" in fits(physical_complete)


def test_fit_not_ready_lists_missing_settings(tgen_partial, fake_tgen_workload):
    f = fit(lab_status(tgen_partial), fake_tgen_workload)
    assert not f.ready and {m.field for m in f.missing} == {"plugins/tgen/location"}
    assert f.missing[0].state == "missing" and f.missing[0].path == "sites/tgen1.yaml"
    assert f.smoke_argv is None and not f.has_smoke


def test_fit_with_invalid_setting_is_broken(tgen_partial, fake_tgen_workload):
    edit_yaml(
        tgen_partial / "fabric/sites/tgen1.yaml",
        lambda d: d.update(plugins={"tgen": {"location": "x", "speed": ["no"]}}),
    )
    f = fit(lab_status(tgen_partial), fake_tgen_workload)
    assert [(m.field, m.state) for m in f.missing] == [("plugins/tgen/speed", "broken")]


def test_ready_fit_gets_the_smoke_argv(tgen_partial, fake_tgen_workload):
    edit_yaml(
        tgen_partial / "fabric/sites/tgen1.yaml",
        lambda d: d.update(plugins={"tgen": {"location": "10.0.0.1"}}),
    )
    f = fit(lab_status(tgen_partial), fake_tgen_workload)
    assert f.ready and f.missing == []
    deployed = tgen_partial / "fabric/deployed/tgen1@tgen1.yaml"
    assert f.smoke_argv == ["run", "tgen", "-t", str(deployed), "--tags", "smoke=true"]


def test_traffic_smoke_argv_on_containerlab_names_the_bound_file(clab_min):
    f = fit(lab_status(clab_min), "fabricgym.traffic")
    assert f.ready and f.has_smoke and f.plugin is not None
    assert f.smoke_argv == [
        "run",
        "traffic",
        "-t",
        str(clab_min / "fabric/bound/lab1.yaml"),
        "--duration",
        "5",
        "--tags",
        "smoke=true",
    ]


def test_smoke_argv_names_the_deployed_file(physical_complete):
    fabric = physical_complete / "fabric"
    (fabric / "deployed/lab1@lab1.yaml").rename(fabric / "deployed/mine.yaml")
    argv = fit(lab_status(physical_complete), "fabricgym.traffic").smoke_argv
    assert argv[:4] == ["run", "traffic", "-t", str(fabric / "deployed/mine.yaml")]


def test_smoke_argv_on_containerlab_names_a_deployed_file_once_there_is_one(clab_min):
    """A lab deployed by hand: `run -t <label>` would resolve to the deployed file."""
    fabric = clab_min / "fabric"
    (fabric / "bound").mkdir()
    (fabric / "bound/lab1.yaml").write_text(_CLAB_BOUND)
    write_deployed(clab_min, "lab1")
    argv = fit(lab_status(clab_min), "fabricgym.traffic").smoke_argv
    assert argv[3] == str(fabric / "deployed/lab1.yaml")


def test_smoke_argv_resolves_to_its_own_file_beside_a_same_named_lab(physical_complete):
    """A path, not a label: two labs sharing a name do not make it ambiguous."""
    from fabricgym._cli.run import resolve_run_topology

    argv = fit(lab_status(physical_complete), "fabricgym.traffic").smoke_argv
    assert resolve_run_topology(argv[3]) == Path(argv[3])


def test_a_required_run_option_the_preset_lacks_makes_the_fit_not_ready(
    clab_min, needs_config_workload
):
    f = fit(lab_status(clab_min), needs_config_workload)
    assert not f.ready and f.smoke_argv is None
    assert [(m.kind, m.state, m.field, m.reason) for m in f.missing] == [
        ("workload", "missing", "options/config", "the smoke run needs --config")
    ]


def test_a_required_run_option_the_preset_supplies_is_ready(clab_min, monkeypatch):
    name = _register(monkeypatch, replace(NEEDS_CONFIG, smoke={"config": "smoke.yaml"}))
    f = fit(lab_status(clab_min), name)
    assert f.ready and f.missing == []
    assert f.smoke_argv is not None and "--config" in f.smoke_argv


def test_every_smoke_preset_uses_the_workloads_own_options():
    default_registry.discover_plugins()
    for d in default_registry.all():
        own = {p.name for p in d.params} | {p.name for p in _shared_params(d)}
        assert set(d.smoke or {}) <= own, d.qualified_name


def test_smoke_argv_parses(clab_min, physical_complete, monkeypatch):
    """Each argv goes through the real `run` app: click parses and converts every
    option (a usage error exits 2); the run itself is stubbed out."""
    import contextlib

    import fabricgym._cli.run as run_module
    import fabricgym._cli.run_execution as run_execution

    calls = []
    monkeypatch.setattr(run_module, "held_for_run", lambda run_id: contextlib.nullcontext())
    monkeypatch.setattr(run_module, "resolve_run_topology", lambda label: label)
    monkeypatch.setattr(run_execution, "execute_workload", lambda **kw: calls.append(kw))
    argvs = [
        f.smoke_argv
        for lab in (clab_min, physical_complete)
        for p in lab_status(lab).pipelines
        for f in p.first_test
        if f.smoke_argv is not None
    ]
    assert argvs
    # Every installed workload, whatever its shape: ready means its argv parses. A fresh
    # registry, as lab status uses: another test may register into default_registry.
    from fabricgym._application.lab_status.first_test import _registry

    for name, defn in _registry().cli_names().items():
        if not missing_options(defn):
            argvs.append(smoke_argv(defn, name, str(clab_min / "fabric/bound/lab1.yaml")))
    for argv in argvs:
        assert argv[0] == "run"
        result = runner.invoke(run_app, argv[1:])
        assert result.exit_code == 0, (argv, result.output)
        assert calls[-1]["tags"] == "smoke=true" and calls[-1]["topology"] == argv[3]
    assert len(calls) == len(argvs)


def test_no_choice_is_recorded(clab_min):
    from tests.unit.application.lab_status.helpers import tree_snapshot

    before = tree_snapshot(clab_min)
    lab_status(clab_min)
    assert tree_snapshot(clab_min) == before


def test_run_takes_no_lab_dir():
    """`smoke_argv` leaves `--lab-dir` out because `run` does not take it; if `run`
    gains it, `smoke_argv` must pass the lab."""
    app = build_run_app()  # its commands are default_registry's as it is now
    for name in default_registry.cli_names():
        result = runner.invoke(app, [name, "--help"])
        assert result.exit_code == 0, result.output
        assert "--lab-dir" not in result.output, name


def test_lab_status_discovers_the_nos_plugins_once_per_call(
    tgen_partial, fake_tgen_workload, monkeypatch
):
    """The emulator set is built once and handed to each pipeline's first test."""
    from fabricgym._infrastructure.fabric.nos_registry import NosRegistry

    for part in ("sites", "specs"):
        text = (tgen_partial / f"fabric/{part}/tgen1.yaml").read_text()
        (tgen_partial / f"fabric/{part}/tgen2.yaml").write_text(text.replace("tgen1", "tgen2"))
    real = NosRegistry.discover_plugins
    calls: list[int] = []

    def counting(self):
        calls.append(1)
        return real(self)

    monkeypatch.setattr(NosRegistry, "discover_plugins", counting)
    status = lab_status(tgen_partial)
    assert [len(p.first_test) > 0 for p in status.pipelines] == [True, True]
    assert len(calls) == 1


def test_an_unregistered_chassis_kind_is_a_warning(tgen_partial):
    warnings = lab_status(tgen_partial).warnings
    assert (
        "sites/tgen1.yaml: chassis kind tgen-x is not provided by any installed NOS plugin"
        in warnings
    )


def test_a_registered_chassis_kind_is_no_warning(tgen_partial):
    _as_chassis_lab(tgen_partial, "keysight-aresone")
    assert not [w for w in lab_status(tgen_partial).warnings if "chassis kind" in w]
