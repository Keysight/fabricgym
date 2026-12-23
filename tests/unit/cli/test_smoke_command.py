"""
Tests for smoke CLI command and helpers.
"""

import os
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import pytest
import typer
import yaml
from typer.testing import CliRunner

from fabricgym._cli.smoke import SmokeValidator, read_pair_results, smoke

runner = CliRunner()

# The command alone, as `fabricgym smoke` runs it without the top-level callback.
smoke_app = typer.Typer()
smoke_app.command()(smoke)

# The smoke fabric's two hosts, each declaring the netdev source as its kind does.
DECLARED_NODES = [
    SimpleNamespace(name="host1", telemetry=["netdev"]),
    SimpleNamespace(name="host2", telemetry=["netdev"]),
]


class TestSmokeValidator:
    """Tests for SmokeValidator pre-flight checks."""

    @patch("shutil.which")
    @patch("subprocess.run")
    def test_check_docker_success(self, mock_run, mock_which):
        """Test Docker check when Docker is running."""
        mock_which.return_value = "/usr/local/bin/docker"
        mock_run.return_value = Mock(returncode=0, stdout="Docker info...")

        passed, message = SmokeValidator.check_docker()

        assert passed is True
        assert "Docker running" in message
        mock_which.assert_called_once_with("docker")
        mock_run.assert_called_once()

    @patch("shutil.which")
    def test_check_docker_not_installed(self, mock_which):
        """Test Docker check when Docker is not installed."""
        mock_which.return_value = None

        passed, message = SmokeValidator.check_docker()

        assert passed is False
        assert "Docker not found" in message
        assert "docker.com" in message

    @patch("shutil.which")
    @patch("subprocess.run")
    def test_check_docker_daemon_not_running(self, mock_run, mock_which):
        """Test Docker check when daemon is not running."""
        mock_which.return_value = "/usr/local/bin/docker"
        mock_run.return_value = Mock(returncode=1)

        passed, message = SmokeValidator.check_docker()

        assert passed is False
        assert "daemon not running" in message
        assert "Start Docker Desktop" in message

    @patch("shutil.which")
    @patch("subprocess.run")
    def test_check_docker_timeout(self, mock_run, mock_which):
        """Test Docker check when command times out."""
        mock_which.return_value = "/usr/local/bin/docker"
        mock_run.side_effect = Exception("Timeout")

        passed, message = SmokeValidator.check_docker()

        assert passed is False
        assert "failed" in message

    def test_check_topology_file_exists(self, tmp_path):
        """Test topology check when config files exist."""
        with patch.object(Path, "exists", return_value=True):
            passed, message = SmokeValidator.check_topology_file()

        assert passed is True
        assert "Topology config files found" in message

    def test_check_topology_file_missing(self, tmp_path):
        """Test topology check when config files are missing."""
        with patch.object(Path, "exists", return_value=False):
            passed, message = SmokeValidator.check_topology_file()

        assert passed is False
        assert "Missing topology files" in message
        assert "Run fabricgym setup to restore them." in message

    @patch.object(SmokeValidator, "check_docker")
    @patch.object(SmokeValidator, "check_containerlab")
    @patch.object(SmokeValidator, "check_topology_file")
    def test_validate_all_success(self, mock_topo, mock_clab, mock_docker):
        """Test validate_all when all checks pass."""
        mock_docker.return_value = (True, "Docker running")
        mock_clab.return_value = (True, "containerlab found")
        mock_topo.return_value = (True, "Topology found")

        result = SmokeValidator.validate_all()

        assert result is True
        mock_docker.assert_called_once()
        mock_clab.assert_called_once()
        mock_topo.assert_called_once()

    @patch.object(SmokeValidator, "check_docker")
    @patch.object(SmokeValidator, "check_containerlab")
    @patch.object(SmokeValidator, "check_topology_file")
    def test_validate_all_docker_fails(self, mock_topo, mock_clab, mock_docker):
        """Test validate_all when Docker check fails."""
        mock_docker.return_value = (False, "Docker not running")
        mock_clab.return_value = (True, "containerlab found")
        mock_topo.return_value = (True, "Topology found")

        result = SmokeValidator.validate_all()

        assert result is False

    @patch.object(SmokeValidator, "check_docker")
    @patch.object(SmokeValidator, "check_containerlab")
    @patch.object(SmokeValidator, "check_topology_file")
    def test_validate_all_topology_fails(self, mock_topo, mock_clab, mock_docker):
        """Test validate_all when topology check fails."""
        mock_docker.return_value = (True, "Docker running")
        mock_clab.return_value = (True, "containerlab found")
        mock_topo.return_value = (False, "Topology not found")

        result = SmokeValidator.validate_all()

        assert result is False

    @patch.object(SmokeValidator, "check_docker")
    @patch.object(SmokeValidator, "check_topology_file")
    def test_validate_all_both_fail(self, mock_topo, mock_docker):
        """Test validate_all when both checks fail."""
        mock_docker.return_value = (False, "Docker not running")
        mock_topo.return_value = (False, "Topology not found")

        result = SmokeValidator.validate_all()

        assert result is False


class TestSmokeRunCommand:
    """Tests for 'fabricgym smoke run' command execution paths."""

    @patch("fabricgym._cli.smoke.SmokeValidator.validate_all")
    def test_run_exits_on_preflight_failure(self, mock_validate):
        """Test that run exits code 1 when pre-flight checks fail."""
        mock_validate.return_value = False

        result = runner.invoke(smoke_app, [])

        assert result.exit_code == 1
        assert "Pre-flight checks failed" in result.stdout

    @patch("fabricgym._cli.smoke.SmokeValidator.validate_all")
    def test_run_exits_when_yaml_load_fails(self, mock_validate):
        """Test that run exits code 1, before deploying, when the fabric spec cannot be loaded."""
        from fabricgym._cli.fabric import _paths

        mock_validate.return_value = True
        # Break the shipped spec in this test's own installation, so the real
        # loader fails the way a corrupt file would.
        spec = _paths().library.fabric_dir / "examples" / "p2p-linux.yaml"
        workspace = Path(os.environ["FABRICGYM_BOOTSTRAP_DIR"]).parent
        assert spec.is_relative_to(workspace)
        spec.unlink()  # never write through a link into the source tree
        spec.write_text("fabric: [unclosed\n")
        deployer = Mock()

        with patch("fabricgym._cli.fabric._load_deployer", return_value=deployer):
            result = runner.invoke(smoke_app, [])

        assert result.exit_code == 1
        assert isinstance(result.exception, yaml.YAMLError)
        deployer.deploy.assert_not_called()

    @patch("fabricgym._cli.smoke.SmokeValidator.validate_all")
    def test_run_calls_cleanup_on_success(self, mock_validate, tmp_path):
        """Test that deployer.destroy is called on successful completion."""
        mock_validate.return_value = True

        mock_deployed = Mock()
        mock_deployed.name = "smoke-2h"
        mock_deployed.hosts.return_value = [Mock(), Mock()]
        mock_deployed.model_copy.return_value = mock_deployed

        mock_deployer = Mock()
        mock_deployer.deploy.return_value = mock_deployed

        mock_result = Mock()
        mock_result.metrics.jct_seconds = 10.0
        mock_result.metrics.throughput_gbps = 85.0
        mock_result.telemetry = {"status": "ok"}

        mock_orch = Mock()
        mock_orch.execute.return_value = mock_result

        mock_rs = Mock()
        mock_rs.params = {}
        mock_bound = Mock()
        mock_bound.nodes = DECLARED_NODES

        with (
            patch("fabricgym._cli.fabric._paths"),
            patch("fabricgym._cli.fabric._scoped_dirs", return_value=[Path("fabric")]),
            patch("fabricgym._application.fabric_resolver.resolve_spec", return_value=mock_rs),
            patch("fabricgym._cli.fabric._discover_profiles_from_binding", return_value=({}, {})),
            patch("fabricgym._application.fabric_build.build_topology", return_value=mock_bound),
            patch("fabricgym._cli.fabric._load_deployer", return_value=mock_deployer),
            patch(
                "fabricgym._infrastructure.fabric.fabric_checks.measure_bandwidth",
                return_value=5.0,
            ),
            patch(
                "fabricgym._application.orchestrator.RunOrchestrator",
                return_value=mock_orch,
            ),
            patch("fabricgym._infrastructure.workloads.connectivity.ConnectivityRunner"),
            patch(
                "fabricgym._infrastructure.storage.filesystem.FileSystemRepository",
                return_value=_storage(tmp_path / "run"),
            ),
            patch("fabricgym._infrastructure.telemetry.factory.create_telemetry_manager"),
            patch("fabricgym._utils.logging.configure_logging"),
            patch("fabricgym._domain.run.Run", return_value=Mock()),
        ):
            result = runner.invoke(smoke_app, [])

        assert result.exit_code == 0
        mock_deployer.destroy.assert_called_once_with(mock_deployed, reason="smoke_test")

    @patch("fabricgym._cli.smoke.SmokeValidator.validate_all")
    def test_run_attempts_cleanup_on_exception(self, mock_validate):
        """Test that deployer.destroy is attempted when execution fails."""
        mock_validate.return_value = True

        mock_deployed = Mock()
        mock_deployed.name = "smoke-2h"
        mock_deployed.hosts.return_value = [Mock(), Mock()]
        mock_deployed.model_copy.return_value = mock_deployed

        mock_deployer = Mock()
        mock_deployer.deploy.return_value = mock_deployed

        mock_orch = Mock()
        mock_orch.execute.side_effect = RuntimeError("connectivity failed")

        mock_rs = Mock()
        mock_rs.params = {}
        mock_bound = Mock()
        mock_bound.nodes = DECLARED_NODES

        with (
            patch("fabricgym._cli.fabric._paths"),
            patch("fabricgym._cli.fabric._scoped_dirs", return_value=[Path("fabric")]),
            patch("fabricgym._application.fabric_resolver.resolve_spec", return_value=mock_rs),
            patch("fabricgym._cli.fabric._discover_profiles_from_binding", return_value=({}, {})),
            patch("fabricgym._application.fabric_build.build_topology", return_value=mock_bound),
            patch("fabricgym._cli.fabric._load_deployer", return_value=mock_deployer),
            patch(
                "fabricgym._infrastructure.fabric.fabric_checks.measure_bandwidth",
                return_value=None,
            ),
            patch(
                "fabricgym._application.orchestrator.RunOrchestrator",
                return_value=mock_orch,
            ),
            patch("fabricgym._infrastructure.workloads.connectivity.ConnectivityRunner"),
            patch("fabricgym._infrastructure.storage.filesystem.FileSystemRepository"),
            patch("fabricgym._infrastructure.telemetry.factory.create_telemetry_manager"),
            patch("fabricgym._utils.logging.configure_logging"),
            patch("fabricgym._domain.run.Run", return_value=Mock()),
        ):
            result = runner.invoke(smoke_app, [])

        assert result.exit_code == 1
        assert "Smoke test failed" in result.stdout
        assert "Troubleshooting" in result.stdout
        mock_deployer.destroy.assert_called_once_with(mock_deployed, reason="smoke_test")

    @patch("fabricgym._cli.smoke.SmokeValidator.validate_all")
    def test_run_handles_cleanup_failure_gracefully(self, mock_validate):
        """Test that cleanup failure after exception is handled gracefully."""
        mock_validate.return_value = True

        mock_deployed = Mock()
        mock_deployed.name = "smoke-2h"
        mock_deployed.hosts.return_value = [Mock(), Mock()]
        mock_deployed.model_copy.return_value = mock_deployed

        mock_deployer = Mock()
        mock_deployer.deploy.return_value = mock_deployed
        mock_deployer.destroy.side_effect = RuntimeError("Docker unreachable")

        mock_orch = Mock()
        mock_orch.execute.side_effect = RuntimeError("connectivity failed")

        mock_rs = Mock()
        mock_rs.params = {}
        mock_bound = Mock()
        mock_bound.nodes = DECLARED_NODES

        with (
            patch("fabricgym._cli.fabric._paths"),
            patch("fabricgym._cli.fabric._scoped_dirs", return_value=[Path("fabric")]),
            patch("fabricgym._application.fabric_resolver.resolve_spec", return_value=mock_rs),
            patch("fabricgym._cli.fabric._discover_profiles_from_binding", return_value=({}, {})),
            patch("fabricgym._application.fabric_build.build_topology", return_value=mock_bound),
            patch("fabricgym._cli.fabric._load_deployer", return_value=mock_deployer),
            patch(
                "fabricgym._infrastructure.fabric.fabric_checks.measure_bandwidth",
                return_value=None,
            ),
            patch(
                "fabricgym._application.orchestrator.RunOrchestrator",
                return_value=mock_orch,
            ),
            patch("fabricgym._infrastructure.workloads.connectivity.ConnectivityRunner"),
            patch("fabricgym._infrastructure.storage.filesystem.FileSystemRepository"),
            patch("fabricgym._infrastructure.telemetry.factory.create_telemetry_manager"),
            patch("fabricgym._utils.logging.configure_logging"),
            patch("fabricgym._domain.run.Run", return_value=Mock()),
        ):
            result = runner.invoke(smoke_app, [])

        assert result.exit_code == 1
        assert "Cleanup issue" in result.stdout or "Warning" in result.stdout


PAIR_ROWS = [
    ("h1", "h2", "at-speed", 9.4),
    ("h2", "h1", "slow", 3.2),
]


def _storage(run_dir: Path, rows=PAIR_ROWS) -> Mock:
    """A storage whose run scope is ``run_dir``; the connectivity table is written there."""
    artifacts = run_dir / "artifacts"
    artifacts.mkdir(parents=True)
    lines = ["sender,receiver,rep,size_mb,bytes,seconds,gbps,retransmits,lost_packets,status"]
    lines += [f"{s},{r},1,,1,2.0,{g},0,,{st}" for s, r, st, g in rows]
    (artifacts / "flows.csv").write_text("\n".join(lines) + "\n")
    storage = MagicMock()
    storage.manager.run_scope.return_value.__enter__.return_value.run_dir = run_dir
    return storage


@contextmanager
def _smoke_run(*, nodes=DECLARED_NODES, telemetry_block=None, rows=PAIR_ROWS):
    """Smoke with everything past the real wiring stubbed: yields the mocks to inspect."""
    deployed = Mock()
    deployed.name = "smoke-2h"
    deployed.hosts.return_value = [Mock(), Mock()]
    deployed.model_copy.return_value = deployed
    deployer = Mock()
    deployer.deploy.return_value = deployed
    result = Mock()
    result.metrics.jct_seconds = 1.0
    result.metrics.throughput_gbps = 5.0
    result.telemetry = telemetry_block
    rs = Mock()
    rs.params = {}
    bound = Mock()
    bound.nodes = nodes
    manager = Mock(name="telemetry_manager")
    with ExitStack() as stack:
        enter = stack.enter_context
        enter(patch("fabricgym._cli.smoke.SmokeValidator.validate_all", return_value=True))
        enter(patch("fabricgym._cli.fabric._paths"))
        enter(patch("fabricgym._cli.fabric._scoped_dirs", return_value=[Path("fabric")]))
        enter(patch("fabricgym._application.fabric_resolver.resolve_spec", return_value=rs))
        enter(patch("fabricgym._cli.fabric._discover_profiles_from_binding", return_value=({}, {})))
        enter(patch("fabricgym._application.fabric_build.build_topology", return_value=bound))
        enter(patch("fabricgym._cli.fabric._load_deployer", return_value=deployer))
        enter(
            patch(
                "fabricgym._infrastructure.fabric.fabric_checks.measure_bandwidth",
                return_value=None,
            )
        )
        orch_cls = enter(patch("fabricgym._application.orchestrator.RunOrchestrator"))
        orch_cls.return_value.execute.return_value = result
        runner_cls = enter(
            patch("fabricgym._infrastructure.workloads.connectivity.ConnectivityRunner")
        )
        tmp = enter(TemporaryDirectory())
        enter(
            patch(
                "fabricgym._infrastructure.storage.filesystem.FileSystemRepository",
                return_value=_storage(Path(tmp) / "run", rows),
            )
        )
        factory = enter(
            patch(
                "fabricgym._infrastructure.telemetry.factory.create_telemetry_manager",
                return_value=manager,
            )
        )
        enter(patch("fabricgym._utils.logging.configure_logging"))
        run_cls = enter(patch("fabricgym._domain.run.Run", return_value=Mock()))
        yield SimpleNamespace(
            deployer=deployer,
            deployed=deployed,
            orchestrator_cls=orch_cls,
            run_cls=run_cls,
            factory=factory,
            manager=manager,
            runner_cls=runner_cls,
            run_dir=Path(tmp) / "run",
        )


OK_BLOCK = {
    "status": "ok",
    "expected": {"netdev": ["host1", "host2"]},
    "recorded": {"netdev": ["host1", "host2"]},
    "workload_recorded": [],
}


class TestSmokeTelemetry:
    """Smoke applies the telemetry rule like any run (spec 4a)."""

    def test_smoke_enables_telemetry(self):
        from fabricgym._domain.telemetry import TelemetryConfig

        with _smoke_run(telemetry_block=OK_BLOCK) as m:
            result = runner.invoke(smoke_app, [])

        assert result.exit_code == 0, result.output
        telemetry = m.run_cls.call_args.kwargs["telemetry"]
        assert isinstance(telemetry, TelemetryConfig) and telemetry.enabled
        assert m.orchestrator_cls.call_args.kwargs["telemetry"] is m.manager
        # The collector is labelled with the run's in-progress marker, as a CLI run's is.
        assert m.factory.call_args.kwargs["run_marker"] is not None

    def test_smoke_reports_metrics_from_manifest(self):
        with _smoke_run(telemetry_block=OK_BLOCK):
            result = runner.invoke(smoke_app, [])

        assert result.exit_code == 0, result.output
        assert "✓ Metrics collected" in result.output
        assert "Metrics collection working" in result.output

    def test_smoke_fails_when_the_manifest_records_no_telemetry(self):
        with _smoke_run(telemetry_block={"status": "disabled"}) as m:
            result = runner.invoke(smoke_app, [])

        assert result.exit_code == 1
        assert "Metrics collected" not in result.output
        assert "Metrics collection working" not in result.output
        assert "telemetry status is 'disabled'" in result.output
        m.deployer.destroy.assert_called_once_with(m.deployed, reason="smoke_test")

    def test_smoke_refuses_before_deploying_when_nothing_would_be_recorded(self):
        unmonitored = [SimpleNamespace(name=n, telemetry=[]) for n in ("host1", "host2")]

        with _smoke_run(nodes=unmonitored) as m:
            result = runner.invoke(smoke_app, [])

        assert result.exit_code == 1
        m.deployer.deploy.assert_not_called()
        m.orchestrator_cls.assert_not_called()

    def test_smoke_refuses_a_topology_built_before_declarations(self):
        legacy = [SimpleNamespace(name=n, telemetry=None) for n in ("host1", "host2")]

        with _smoke_run(nodes=legacy) as m:
            result = runner.invoke(smoke_app, [])

        assert result.exit_code == 1
        assert "rebuild it" in result.output
        m.deployer.deploy.assert_not_called()


class TestSmokeConnectivity:
    """Smoke is a connectivity check: its workload, its runner and what it prints."""

    def test_smoke_runs_the_connectivity_workload(self):
        with _smoke_run(telemetry_block=OK_BLOCK) as m:
            result = runner.invoke(smoke_app, [])

        assert result.exit_code == 0, result.output
        workload = m.run_cls.call_args.kwargs["workload"]
        assert workload.kind == "connectivity" and workload.repetitions == 1
        # Built without a RuntimeContext, so smoke names the artifacts directory itself.
        m.runner_cls.assert_called_once_with(artifacts_dir=m.run_dir / "artifacts")
        assert m.orchestrator_cls.call_args.kwargs["workload_runner"] is m.runner_cls.return_value

    def test_smoke_prints_pairs_and_each_slow_pair_from_the_table(self):
        with _smoke_run(telemetry_block=OK_BLOCK):
            result = runner.invoke(smoke_app, [])

        assert "2/2 pairs reachable" in result.output
        assert "h2 -> h1: 3.2 Gbps" in result.output
        assert "h1 -> h2: 9.4" not in result.output  # at speed: not listed as slow
        assert "Ideal" not in result.output and "quality" not in result.output.lower()

    def test_smoke_reads_telemetry_expectations_from_connectivity(self):
        from fabricgym._domain.workload import WorkloadKind

        seen = []
        with _smoke_run(telemetry_block=OK_BLOCK):
            from fabricgym._domain.workloads.registry import default_registry

            real_get = default_registry.get
            with patch.object(
                default_registry, "get", side_effect=lambda k: seen.append(k) or real_get(k)
            ):
                runner.invoke(smoke_app, [])

        assert seen == [WorkloadKind.CONNECTIVITY]

    def test_read_pair_results_skips_idle_and_counts_unreachable(self, tmp_path):
        (tmp_path / "flows.csv").write_text(
            "sender,receiver,rep,size_mb,bytes,seconds,gbps,retransmits,lost_packets,status\n"
            "h1,h2,1,,1,2.0,9.0,0,,at-speed\n"
            "h2,h1,1,,0,0.0,0.0,,,unreachable\n"
            "h3,,,,,,,,,idle\n"
        )

        assert read_pair_results(tmp_path) == (1, 2, [])

    def test_read_pair_results_without_a_table_fails(self, tmp_path):
        with pytest.raises(RuntimeError, match="wrote no per-pair table"):
            read_pair_results(tmp_path)


class TestSmokeCommandIntegration:
    """Integration tests for smoke command structure."""

    def test_smoke_is_a_top_level_command_and_demo_is_gone(self):
        from fabricgym._cli._tree import command_tree
        from fabricgym._cli.main import app

        commands = command_tree(app).commands
        assert "smoke" in commands and not commands["smoke"].is_group
        assert "demo" not in commands


class TestSmokeFromAnUnrelatedCwd:
    """The smoke steps find their files in the workspace, not the working directory."""

    def test_topology_files_are_found_in_the_workspace(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)

        passed, message = SmokeValidator.check_topology_file()

        assert passed is True, message

    def test_a_missing_file_names_the_workspace_library(self, tmp_path, monkeypatch):
        from fabricgym._config.installation.api import current

        monkeypatch.chdir(tmp_path)
        fabric_dir = current().workspace / "fabric"
        (fabric_dir / "profiles" / "netshoot-host.yaml").unlink()

        passed, message = SmokeValidator.check_topology_file()

        assert passed is False
        assert message == (
            f"Missing topology files in {fabric_dir}: profiles/netshoot-host.yaml. "
            "Run fabricgym setup to restore them."
        )

    @patch("fabricgym._cli.smoke.SmokeValidator.validate_all", return_value=True)
    def test_smoke_resolves_the_workspace_spec(self, _validate, tmp_path, monkeypatch):
        from fabricgym._config.installation.api import current

        monkeypatch.chdir(tmp_path)
        seen: list[Path] = []

        class Stop(Exception):
            pass

        def record(spec, **kwargs):
            seen.append(spec)
            raise Stop

        with (
            patch("fabricgym._application.fabric_resolver.resolve_spec", side_effect=record),
            patch("fabricgym._utils.logging.configure_logging"),
        ):
            result = runner.invoke(smoke_app, [])

        assert isinstance(result.exception, Stop), result.output
        assert seen == [current().workspace / "fabric" / "examples" / "p2p-linux.yaml"]

    def test_setup_verify_smoke_test_uses_the_workspace_spec(self, tmp_path, monkeypatch):
        import subprocess

        from fabricgym._cli import setup as setup_cli
        from fabricgym._config.installation.api import current

        monkeypatch.chdir(tmp_path)
        commands: list[list[str]] = []
        monkeypatch.setattr(
            subprocess, "run", lambda cmd, **kw: commands.append(cmd) or Mock(returncode=0)
        )

        setup_cli.run_smoke_test()

        fabric_dir = current().workspace / "fabric"
        assert [c[3:5] for c in commands] == [
            ["fabric", "build"],
            ["run", "--topology"],
        ]
        assert commands[0][5] == str(fabric_dir / "examples" / "p2p-linux.yaml")
        assert commands[1][5] == str(fabric_dir / "bound" / "p2p-linux.yaml")
