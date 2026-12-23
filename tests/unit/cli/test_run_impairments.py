"""`fabricgym run --impairments` / `--ignore-dangling-impairments` (no network, no workload)."""

from __future__ import annotations

import signal
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import typer
from rich.console import Console
from typer.testing import CliRunner

from fabricgym._application.impairments.ledger import Ledger, LedgerEntry, Owner
from fabricgym._application.impairments.session import ImpairmentSession
from fabricgym._domain.fabric.deployed import (
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.impairments.registry import default_registry as impairment_registry
from fabricgym._domain.workloads.progress import ProgressEvent, ProgressLevel
from tests.fabric_paths_helpers import pin, pinned_paths
from tests.impairment_fakes import FakeImpairment, fake_definition

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("workload_pushes_otlp")]

BOUND = (
    "file_kind: bound_topology\nname: t1\ntemplate: point_to_point\nparams: {}\n"
    "platform: containerlab\nnodes: []\nlinks: []\n"
)
GOOD = (
    "impairments:\n"
    "  - name: flap\n    kind: tests.fake\n    target: {id: a}\n"
    "    trigger: {anchor: {kind: run_start}, tolerance: 1.0}\n"
)
UNKNOWN_KIND = (
    "impairments:\n"
    "  - name: flap\n    kind: tests.no-such-kind\n    target: {id: a}\n"
    "    trigger: {anchor: {kind: run_start}, tolerance: 1.0}\n"
)
NO_TARGET_ID = GOOD.replace("{id: a}", "{port: 1}")


def _topology(name: str) -> DeployedTopology:
    """Two hosts (iperf3 needs two endpoints), documentation-range addresses."""
    hosts = [
        DeployedNode(
            name=f"h{i}",
            role=NodeRole.HOST,
            tier=-1,
            profile="adhoc",
            kind="linux",
            nos_version="1",
            fabric_ip=f"192.0.2.{i}",
            control_address=f"198.51.100.{i}",
            interfaces=[],
            executor=ExecutorConfig.model_validate(
                {"type": "ssh", "host": f"198.51.100.{i}", "interface": "eth1"}
            ),
            telemetry=[],
        )
        for i in (1, 2)
    ]
    return DeployedTopology(
        name=name, state=DeploymentState.DEPLOYED, platform="physical", nodes=hosts, links=[]
    )


@pytest.fixture(autouse=True)
def _restore_sigterm():
    before = signal.getsignal(signal.SIGTERM)
    yield
    signal.signal(signal.SIGTERM, before)


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """One configured lab (``lab-a/fabric``); returns that lab's fabric dir."""
    monkeypatch.chdir(tmp_path)
    fabric = tmp_path / "lab-a" / "fabric"
    for sub in ("deployed", "bound"):
        (fabric / sub).mkdir(parents=True)
    (tmp_path / "fabric").mkdir()
    pin(monkeypatch, pinned_paths(tmp_path / "fabric", fabric))
    return fabric


@pytest.fixture
def adapters(monkeypatch) -> dict[str, FakeImpairment]:
    store: dict[str, FakeImpairment] = {}
    monkeypatch.setattr(impairment_registry, "_defs", {})
    impairment_registry.register(fake_definition(adapters=store))
    monkeypatch.setattr(impairment_registry, "discover_plugins", lambda: None)
    return store


class Stubs:
    def __init__(self) -> None:
        self.deployer = MagicMock()
        self.deployer.deploy.side_effect = lambda bound: _topology(bound.name)
        self.orchestrator = MagicMock()
        self.orchestrator.return_value.execute.return_value = MagicMock(
            run_id="r1",
            metrics=MagicMock(jct_seconds=0.0, throughput_gbps=None, sweep_results=None),
            artifacts={},
            telemetry_export_status=None,
        )
        self.contexts: list[Any] = []

    @property
    def orchestrator_kwargs(self) -> dict[str, Any]:
        return dict(self.orchestrator.call_args.kwargs)


@pytest.fixture
def stubs(tmp_path, monkeypatch) -> Stubs:
    """Nothing deploys, measures or runs; results go under ``tmp_path/results``."""
    from fabricgym._domain.workloads import runtime
    from fabricgym._infrastructure.storage import filesystem

    s = Stubs()
    monkeypatch.setattr("fabricgym._cli.run_execution._load_deployer", lambda *a, **k: s.deployer)
    monkeypatch.setattr("fabricgym._cli.fabric._validate_deploy_inputs", lambda *a, **k: None)
    monkeypatch.setattr("fabricgym._cli.run_execution.measure_bandwidth", lambda *a, **k: None)
    monkeypatch.setattr("fabricgym._application.orchestrator.RunOrchestrator", s.orchestrator)
    real_repo, real_ctx = filesystem.FileSystemRepository, runtime.RuntimeContext
    monkeypatch.setattr(
        filesystem, "FileSystemRepository", lambda: real_repo(results_root=tmp_path / "results")
    )

    def ctx(**kwargs: Any) -> Any:
        made = real_ctx(**kwargs)
        s.contexts.append(made)
        return made

    monkeypatch.setattr(runtime, "RuntimeContext", ctx)
    return s


def _args(topology: Path, **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "console": Console(),
        "topology": topology,
        "workload": "traffic",
        "message_sizes": "1024",
        "repetitions": 1,
        "tags": "",
        "fresh_telemetry": False,
        "cicd": True,
        "generate_report": False,
        "adaptive_sampling": False,
        "cv_threshold": 10.0,
        "max_repetitions": 5,
        "output_dir": None,
        "save_process_logs": False,
        "quiet": True,
        "verbose": False,
    }
    base.update(overrides)
    return base


def _deployed_file(lab: Path, name: str = "t1") -> Path:
    path = lab / "deployed" / f"{name}.yaml"
    _topology(name).save_yaml(path)
    return path


def _bound_file(lab: Path) -> Path:
    path = lab / "bound" / "t1.yaml"
    path.write_text(BOUND)
    return path


def _seed_dangling(lab: Path, fabric_name: str = "t1") -> None:
    Ledger(lab, fabric_name).add(
        LedgerEntry("old", "tests.fake", {"target": {"id": "a"}}, 1, Owner("h", 1, "x", "r"))
    )


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "imp.yaml"
    path.write_text(text)
    return path


def _flat(text: str) -> str:
    """Console output with Rich's line wrapping undone."""
    return " ".join(text.split())


def _run_dirs(tmp_path: Path) -> list[Path]:
    """Anything a run left in the results root's runs/ or debug/."""
    roots = [tmp_path / "results" / "runs", tmp_path / "results" / "debug"]
    return sorted(p for root in roots if root.exists() for p in root.rglob("*"))


# --- the dangling-entry refusal (every run, with or without impairments) ---


def test_dangling_entry_blocks_run_before_deploy(lab, stubs, capsys):
    from fabricgym._cli.run_execution import execute_workload

    _seed_dangling(lab)
    with pytest.raises(typer.Exit) as exc:
        execute_workload(**_args(_bound_file(lab)))
    assert exc.value.exit_code == 1
    assert "fabricgym impairments recover t1" in _flat(capsys.readouterr().out)
    stubs.deployer.deploy.assert_not_called()
    stubs.orchestrator.assert_not_called()


def test_ignored_dangling_entry_runs_and_is_handed_to_the_orchestrator(lab, stubs):
    from fabricgym._cli.run_execution import execute_workload

    _seed_dangling(lab)
    execute_workload(**_args(_deployed_file(lab), ignore_dangling_impairments=True))
    session = stubs.orchestrator_kwargs["impairments"]
    assert isinstance(session, ImpairmentSession)
    assert [e.name for e in session.ignored_dangling] == ["old"]
    assert session.active


def test_dangling_entry_in_another_hierarchy_blocks_a_cli_run(lab, stubs, tmp_path, capsys):
    # A library topology ledgers into the library; trials.run() writes to the
    # lab. Preflight reads both, so the lab's entry blocks the CLI run too.
    from fabricgym._cli.run_execution import execute_workload

    library = tmp_path / "fabric"
    (library / "deployed").mkdir()
    topology = _deployed_file(library)
    _seed_dangling(lab)
    with pytest.raises(typer.Exit) as exc:
        execute_workload(**_args(topology))
    assert exc.value.exit_code == 1
    out = _flat(capsys.readouterr().out)
    assert "fabricgym impairments recover t1" in out
    # Rich folds a long path mid-word, so compare with all whitespace removed.
    assert str(lab / "impairments" / "t1.yaml") in "".join(out.split())
    stubs.orchestrator.assert_not_called()

    execute_workload(**_args(topology, ignore_dangling_impairments=True))
    session = stubs.orchestrator_kwargs["impairments"]
    assert [e.name for e in session.ignored_dangling] == ["old"]
    assert [e["name"] for e in session.summary()["ignored_dangling"]] == ["old"]
    # The write target is still the topology's hierarchy, the library.
    assert session._ledger.path == library / "impairments" / "t1.yaml"


def test_no_impairments_and_clean_ledger_leaves_the_run_unchanged(lab, stubs):
    from fabricgym._cli.run_execution import execute_workload

    execute_workload(**_args(_deployed_file(lab)))
    assert stubs.orchestrator_kwargs["impairments"] is None
    broker = stubs.orchestrator_kwargs["progress_broker"]
    assert stubs.contexts[0].progress == broker.emit
    stubs.contexts[0].on_cancel(lambda _reason: None)  # the default: accepted, never called


# --- declared impairments ---


def test_declared_impairments_reach_the_orchestrator_and_tee_progress(
    lab, stubs, adapters, tmp_path
):
    from fabricgym._cli.run_execution import execute_workload

    execute_workload(**_args(_bound_file(lab), impairments_file=_write(tmp_path, GOOD)))
    stubs.deployer.deploy.assert_called_once()
    session = stubs.orchestrator_kwargs["impairments"]
    assert isinstance(session, ImpairmentSession)
    assert session.active
    # The session emits its spans through the run's own collector (R13-OTEL).
    assert session._otel is stubs.orchestrator_kwargs["otel"]
    seen: list[Any] = []
    session.events.subscribe(seen.append)
    stubs.contexts[0].progress(ProgressEvent(levels=(ProgressLevel("trial", 1, 2),)))
    assert [(e.kind, e.levels) for e in seen] == [("progress", {"trial": 1})]
    # A runner's cancel hook reaches the session that calls it on a failed firing.
    hook = lambda _reason: None  # noqa: E731
    stubs.contexts[0].on_cancel(hook)
    assert session._cancel_hooks == [hook]


def test_malformed_impairments_file_rejected_before_deploy(lab, stubs, tmp_path, capsys):
    from fabricgym._cli.run_execution import execute_workload

    with pytest.raises(typer.Exit) as exc:
        execute_workload(
            **_args(_bound_file(lab), impairments_file=_write(tmp_path, "impairments: [1]\n"))
        )
    assert exc.value.exit_code == 1
    assert "imp.yaml" in _flat(capsys.readouterr().out)
    stubs.deployer.deploy.assert_not_called()


def test_target_rejected_after_deploy_leaves_no_run_dir(lab, stubs, adapters, tmp_path, capsys):
    """The topology-dependent check needs the deployed topology; a refusal is filed nowhere."""
    from fabricgym._cli.run_execution import execute_workload

    with pytest.raises(typer.Exit) as exc:
        execute_workload(**_args(_bound_file(lab), impairments_file=_write(tmp_path, NO_TARGET_ID)))
    assert exc.value.exit_code == 1
    assert "impairment 'flap': target needs 'id'" in _flat(capsys.readouterr().out)
    stubs.deployer.deploy.assert_called_once()
    stubs.orchestrator.assert_not_called()
    assert _run_dirs(tmp_path) == []


def test_live_target_check_rejects_before_the_workload(lab, stubs, tmp_path, monkeypatch, capsys):
    from fabricgym._cli.run_execution import execute_workload

    monkeypatch.setattr(impairment_registry, "_defs", {})
    impairment_registry.register(fake_definition(preflight_errors=["port is down"]))
    monkeypatch.setattr(impairment_registry, "discover_plugins", lambda: None)
    with pytest.raises(typer.Exit) as exc:
        execute_workload(**_args(_deployed_file(lab), impairments_file=_write(tmp_path, GOOD)))
    assert exc.value.exit_code == 1
    assert "impairment 'flap': port is down" in _flat(capsys.readouterr().out)
    stubs.orchestrator.assert_not_called()
    assert _run_dirs(tmp_path) == []


# --- through the CLI ---


def test_cli_unknown_kind_exits_1_before_deploy(lab, stubs, adapters, tmp_path):
    from fabricgym._cli.main import app

    result = CliRunner().invoke(
        app,
        [
            "run",
            "traffic",
            "-t",
            str(_bound_file(lab)),
            "--impairments",
            str(_write(tmp_path, UNKNOWN_KIND)),
            "--cicd",
        ],
    )
    assert result.exit_code == 1, result.output
    assert "no impairment kind 'tests.no-such-kind' is registered" in _flat(result.output)
    stubs.deployer.deploy.assert_not_called()
    stubs.orchestrator.assert_not_called()


@pytest.mark.parametrize("flag", [True, False])
def test_cli_passes_both_flags_through(lab, tmp_path, monkeypatch, flag):
    from fabricgym._cli.main import app

    seen: dict[str, Any] = {}
    monkeypatch.setattr(
        "fabricgym._cli.run_execution.execute_workload", lambda **kw: seen.update(kw)
    )
    imp = _write(tmp_path, GOOD)
    argv = ["run", "traffic", "-t", str(_deployed_file(lab)), "--impairments", str(imp)]
    result = CliRunner().invoke(app, argv + (["--ignore-dangling-impairments"] if flag else []))
    assert result.exit_code == 0, result.output
    assert seen["impairments_file"] == imp
    assert seen["ignore_dangling_impairments"] is flag


def test_cli_corrupt_ledger_exits_1_with_a_message(lab, stubs):
    from fabricgym._cli.main import app

    ledger = Ledger(lab, "t1").path
    ledger.parent.mkdir(parents=True)
    ledger.write_text("entries: [garbage\n")
    result = CliRunner().invoke(app, ["run", "traffic", "-t", str(_deployed_file(lab))])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)  # a refusal, not a traceback
    out = _flat(result.output)  # the tmp path itself may be wrapped mid-word
    assert "impairment ledger" in out
    assert "is corrupt" in out
    assert "fix or delete the file by hand" in out
    stubs.orchestrator.assert_not_called()
