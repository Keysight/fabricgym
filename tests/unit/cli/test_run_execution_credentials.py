"""Run-side credential store loading and validation gate."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import typer

from fabricgym._cli.run_execution import execute_workload
from fabricgym._domain.fabric.deployed import (
    DeployedTopology,
    DeploymentState,
)
from tests.unit.cli.helpers import common_run_args, write_deployed

pytestmark = pytest.mark.usefixtures("cwd_workspace", "workload_pushes_otlp")


def test_credential_ref_set_but_no_credentials_label_fails(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # not the clone's own fabric/ and lab dirs
    """A deployed.yaml that has executor.credential_ref but no top-level
    credentials label must fail clearly — operator hasn't told us where to
    find the credentials."""
    topo_path = write_deployed(tmp_path, credentials=None, cred_ref="agent")
    with pytest.raises(typer.BadParameter, match="credential_ref.*--credentials"):
        execute_workload(**common_run_args(topo_path))


def test_legacy_deployed_without_cred_ref_does_not_load_store(tmp_path, monkeypatch):
    """A legacy deployed.yaml (both fields null) does not trigger store loading;
    workloads fall back to OS-user subprocess SSH (existing behavior)."""
    topo_path = write_deployed(tmp_path, credentials=None, cred_ref=None)
    loaded = []
    monkeypatch.setattr(
        "fabricgym._domain.fabric.credentials.CredentialStore.load_yaml",
        lambda p: loaded.append(p) or MagicMock(),
    )
    # We don't want to actually run the workload — patch the runner to no-op.
    with patch("fabricgym._infrastructure.workloads.traffic.TrafficRunner") as mock_runner:
        mock_runner.return_value = MagicMock()
        with patch("fabricgym._application.orchestrator.RunOrchestrator") as mock_orch:
            mock_orch.return_value.execute.return_value = MagicMock(
                run_id="r1",
                metrics=MagicMock(jct_seconds=0.0, throughput_gbps=None, sweep_results=None),
                artifacts={},
                run_name="e1",
            )
            try:
                execute_workload(**common_run_args(topo_path))
            except (typer.Exit, SystemExit, Exception):  # noqa: BLE001
                pass  # downstream may bail on storage/telemetry; we only assert the gate didn't load
    assert loaded == []


def test_credentials_label_resolves_and_loads_store(tmp_path, monkeypatch):
    cred_yaml = tmp_path / "fabric" / "credentials" / "physical-lab.yaml"
    cred_yaml.parent.mkdir(parents=True)
    cred_yaml.write_text(
        "file_kind: credentials\n"
        "credentials:\n"
        "  agent:\n"
        "    method: ssh_agent\n"
        "    username: agent-user\n"
    )
    monkeypatch.chdir(tmp_path)
    topo_path = write_deployed(tmp_path, credentials="physical-lab", cred_ref="agent")

    with patch("fabricgym._infrastructure.workloads.traffic.TrafficRunner") as mock_runner_cls:
        mock_runner_cls.return_value = MagicMock()
        with patch("fabricgym._application.orchestrator.RunOrchestrator") as mock_orch:
            mock_orch.return_value.execute.return_value = MagicMock(
                run_id="r1",
                metrics=MagicMock(jct_seconds=0.0, throughput_gbps=None, sweep_results=None),
                artifacts={},
                run_name="e1",
            )
            try:
                execute_workload(**common_run_args(topo_path))
            except (typer.Exit, SystemExit, Exception):  # noqa: BLE001
                pass
        # The runner constructor should have been called with credential_store=<store>
        kwargs = mock_runner_cls.call_args.kwargs
        store = kwargs.get("credential_store")
        assert store is not None
        assert "agent" in store


def test_bound_path_loads_store_from_bound_credentials(tmp_path, monkeypatch):
    """`fabricgym run -t bound.yaml` should load the credential store from
    bound.credentials and thread it through both the deployer and the runner.

    Without this, physical-platform bound deploys raise BadParameter at
    _load_deployer time because `--credentials` isn't propagated to the
    implicit deploy step that `fabricgym run -t <bound>` performs.
    """
    cred_yaml = tmp_path / "fabric" / "credentials" / "physical-lab.yaml"
    cred_yaml.parent.mkdir(parents=True)
    cred_yaml.write_text(
        "file_kind: credentials\n"
        "credentials:\n"
        "  agent:\n"
        "    method: ssh_agent\n"
        "    username: agent-user\n"
    )
    monkeypatch.chdir(tmp_path)

    # Minimal bound topology embedding `credentials: physical-lab`.
    bound_yaml = tmp_path / "bound.yaml"
    bound_yaml.write_text(
        "file_kind: bound_topology\n"
        "name: t\n"
        "template: flat\n"
        "params:\n"
        "  hosts: 0\n"
        "platform: containerlab\n"
        "credentials: physical-lab\n"
        "nodes: []\n"
        "links: []\n"
    )

    # Patch the deployer factory to a no-op deployer that returns a deployed
    # topology (so we can inspect how _load_deployer was called).
    fake_deployer = MagicMock()
    fake_deployer.deploy.return_value = DeployedTopology(
        name="t",
        state=DeploymentState.DEPLOYED,
        platform="containerlab",
        nodes=[],
        links=[],
        credentials="physical-lab",
    )
    load_deployer_calls: list[dict] = []

    def fake_load_deployer(*a, **kw):
        load_deployer_calls.append({"args": a, "kwargs": kw})
        return fake_deployer

    # _load_deployer and measure_bandwidth are hoisted to run_execution module
    # level; patch the names in that module's namespace.
    monkeypatch.setattr("fabricgym._cli.run_execution._load_deployer", fake_load_deployer)
    monkeypatch.setattr("fabricgym._cli.run_execution.measure_bandwidth", lambda *a, **kw: None)
    # containerlab platform file needed for _validate_deploy_inputs
    (tmp_path / "fabric" / "platforms").mkdir(parents=True, exist_ok=True)
    (tmp_path / "fabric" / "platforms" / "containerlab.yaml").write_text(
        "file_kind: platform\nname: containerlab\n"
        "addressing:\n  source: allocate\n  fabric_base: '10.0.0.0/24'\n"
        "  host_base: '10.0.0.0/24'\n"
        "  fabric_prefix: 24\n  host_prefix: 24\n"
        "role_defaults: {spine: {nos: linux}, leaf: {nos: linux}, host: {nos: linux}}\n"
        "kind_mappings:\n  linux:\n    config_method: exec\n    telemetry: none\n"
    )

    with (
        patch("fabricgym._infrastructure.workloads.traffic.TrafficRunner") as mock_runner_cls,
        patch("fabricgym._validation.topology_lint.TopologyLinter.fix_modeline"),
    ):
        mock_runner_cls.return_value = MagicMock()
        with patch("fabricgym._application.orchestrator.RunOrchestrator") as mock_orch:
            mock_orch.return_value.execute.return_value = MagicMock(
                run_id="r1",
                metrics=MagicMock(jct_seconds=0.0, throughput_gbps=None, sweep_results=None),
                artifacts={},
                run_name="e1",
            )
            try:
                execute_workload(**common_run_args(bound_yaml))
            except (typer.Exit, SystemExit, Exception):  # noqa: BLE001
                pass

        # _load_deployer should have been called with credential_store=<store>
        assert load_deployer_calls, "_load_deployer was never called"
        deploy_kwargs = load_deployer_calls[-1]["kwargs"]
        deploy_store = deploy_kwargs.get("credential_store")
        assert deploy_store is not None, (
            "_load_deployer should receive credential_store loaded from bound.credentials"
        )
        assert "agent" in deploy_store

        # Runner should also see the same store.
        run_kwargs = mock_runner_cls.call_args.kwargs
        run_store = run_kwargs.get("credential_store")
        assert run_store is not None
        assert "agent" in run_store


def test_bad_otel_config_leaves_run_scope_empty(tmp_path, monkeypatch):
    """The collector is built before any mkdir, so a config error leaves the
    scope empty (cleanly removed) instead of filing the run under debug/."""
    import fabricgym._infrastructure.telemetry.otel as otel_pkg
    from fabricgym._infrastructure.telemetry.otel import OtelConfigError

    monkeypatch.chdir(tmp_path)

    class _Boom:
        def __init__(self, **kwargs):
            raise OtelConfigError("bad sink")

    monkeypatch.setattr(otel_pkg, "OtelCollection", _Boom)
    results_root = tmp_path / "results"
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(results_root))
    topo_path = write_deployed(tmp_path, credentials=None, cred_ref=None)
    with pytest.raises((typer.Exit, SystemExit)):
        execute_workload(**common_run_args(topo_path))
    assert not list(results_root.rglob("artifacts"))
    debug = results_root / "debug"  # beside runs/ in the results root
    assert not debug.exists() or not any(debug.iterdir())


def test_topology_outside_every_lab_with_several_labs_exits(tmp_path, monkeypatch, capsys):
    """`run` has no --lab-dir: a topology file outside every lab dir is an error
    when several labs are configured, rather than silently picking one."""
    from tests.fabric_paths_helpers import pin, pinned_paths

    monkeypatch.chdir(tmp_path)
    lab_a = tmp_path / "lab-a" / "fabric"
    lab_b = tmp_path / "lab-b" / "fabric"
    lab_a.mkdir(parents=True)
    lab_b.mkdir(parents=True)
    pin(monkeypatch, pinned_paths(tmp_path / "repo" / "fabric", lab_a, lab_b))
    topo_path = write_deployed(tmp_path, credentials="physical-lab", cred_ref="agent")
    with pytest.raises(typer.Exit) as exc:
        execute_workload(**common_run_args(topo_path))
    assert exc.value.exit_code == 1
    assert "outside every lab dir" in capsys.readouterr().out.replace("\n", " ")


def test_an_interactive_run_never_starts_the_setup_wizard(tmp_path, monkeypatch):
    """No first-run wizard inside `run`: the startup check already needs an installation."""
    import fabricgym._cli.config as config_cli
    import fabricgym._cli.setup as setup_cli

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    monkeypatch.setattr(config_cli, "_local_config_exists", lambda: False)

    def no_wizard(*args, **kwargs):
        raise AssertionError("run started the setup wizard")

    monkeypatch.setattr(setup_cli, "_setup", no_wizard)
    monkeypatch.setattr(setup_cli, "wizard", no_wizard)
    topo_path = write_deployed(tmp_path, credentials=None, cred_ref="agent")
    # Reaching the credential check means the wizard step was passed by.
    with pytest.raises(typer.BadParameter, match="credential_ref.*--credentials"):
        execute_workload(**common_run_args(topo_path, cicd=False))
