"""Unit tests for main CLI run command."""

import os

import pytest
from typer.testing import CliRunner

from fabricgym._cli.main import app
from fabricgym._version import __version__

runner = CliRunner()


class TestRunCommandHelp:
    """Test run command help and validation."""

    def test_shows_help_when_no_subcommand(self):
        """Test that help is shown when no subcommand is provided."""
        result = runner.invoke(app, ["run"])

        assert result.exit_code == 0
        assert "Usage:" in result.stdout or "workload" in result.stdout.lower()

    def test_shows_help_with_help_flag(self):
        """Test that 'fabricgym run --help' shows help."""
        result = runner.invoke(app, ["run", "--help"])

        assert result.exit_code == 0
        assert "traffic" in result.stdout.lower()


class TestAppStructure:
    """Test CLI app structure."""

    def test_app_has_run_command(self):
        """Test that app has run command registered."""
        from fabricgym._cli.main import app

        # App should have commands
        assert app.registered_commands is not None or app.info is not None

    def test_app_has_subcommands(self):
        """Test that subcommands are registered."""
        result = runner.invoke(app, ["--help"])

        assert result.exit_code == 0
        # Should list subcommands
        assert "init" in result.stdout or "telemetry" in result.stdout
        assert "results" in result.stdout or "config" in result.stdout


class TestHelpAndNoCommand:
    """Test help display and no-command scenarios."""

    def test_no_command_shows_help(self):
        """Test that running fabricgym with no command shows help."""
        result = runner.invoke(app, [])

        assert result.exit_code == 0
        assert "Usage:" in result.stdout or "Commands:" in result.stdout

    def test_help_command(self):
        """Test explicit help command."""
        result = runner.invoke(app, ["help"])

        assert result.exit_code == 0
        assert "Usage:" in result.stdout or "fabricgym" in result.stdout


class TestVersionCommand:
    """Test version command."""

    def test_version_command_exists(self):
        """Test that version command works."""
        result = runner.invoke(app, ["version"])

        assert result.exit_code == 0
        assert "FabricGym" in result.stdout
        assert f"v{__version__}" in result.stdout


class TestTopologyValidation:
    """Test topology file validation."""

    def test_invalid_topology_file(self):
        """Test error when topology file doesn't exist."""
        result = runner.invoke(app, ["run", "traffic", "--topology", "/nonexistent/file.yaml"])

        # Typer returns exit code 2 for parameter errors
        assert result.exit_code != 0

    def test_empty_topology_path(self):
        """Test error with empty topology path."""
        result = runner.invoke(app, ["run", "traffic", "--topology", ""])

        assert result.exit_code != 0


@pytest.fixture
def sized_run_app(tmp_path):
    """A `run` app with a stand-in workload that owns --message-sizes, and a deployed
    topology file for it.

    No core workload exposes --message-sizes any more (traffic and connectivity
    hide it), so the shared size parser is reached only through a definition that keeps
    it. The topology is already deployed, so a run that gets past parsing deploys nothing.
    """
    from fabricgym._cli import run as run_module
    from fabricgym._domain.fabric.deployed import (
        DeployedNode,
        DeployedTopology,
        DeploymentState,
        ExecutorConfig,
    )
    from fabricgym._domain.fabric.graph import NodeRole
    from fabricgym._domain.workloads.registry import (
        WorkloadCapability,
        WorkloadCategory,
        WorkloadDefinition,
        default_registry,
    )

    default_registry.discover_plugins()
    defn = WorkloadDefinition(
        vendor="standin",
        name="sized",
        description="Stand-in that keeps the shared --message-sizes option",
        provides=[WorkloadCapability(category=WorkloadCategory.BANDWIDTH)],
        params=[],
        runner_factory=lambda ctx: None,
    )
    topology = DeployedTopology(
        name="sized-standin",
        state=DeploymentState.DEPLOYED,
        platform="containerlab",
        nodes=[
            DeployedNode(
                name="host1",
                role=NodeRole.HOST,
                tier=0,
                profile="linux-host",
                kind="linux",
                nos_version="linux",
                control_address="host1.example.com",
                interfaces=[],
                telemetry=["netdev"],
                executor=ExecutorConfig(type="docker", container_name="clab-sized-host1"),
            )
        ],
        links=[],
    )
    topology_path = tmp_path / "sized-standin.deployed.yaml"
    topology.save_yaml(topology_path)

    default_registry.register(defn)
    try:
        yield run_module.build_run_app(), str(topology_path)
    finally:
        default_registry._workloads.pop(defn.qualified_name, None)


class TestMessageSizeValidation:
    """The shared --message-sizes parser, reached through a workload that keeps the option."""

    def test_invalid_message_size_format(self, sized_run_app):
        app_, topology = sized_run_app
        result = runner.invoke(app_, ["sized", "--topology", topology, "--message-sizes", "abc"])

        assert result.exit_code == 1
        assert "could not convert string to float: 'abc'" in result.output

    def test_negative_message_size(self, sized_run_app):
        app_, topology = sized_run_app
        result = runner.invoke(app_, ["sized", "--topology", topology, "--message-sizes", "-100"])

        assert result.exit_code == 1
        assert "All message sizes must be positive" in result.output


class TestRepetitionsValidation:
    """Test repetitions parameter validation."""

    @pytest.mark.parametrize("value", ["0", "-5"])
    def test_non_positive_repetitions(self, sized_run_app, value):
        app_, topology = sized_run_app
        result = runner.invoke(app_, ["sized", "--topology", topology, "--repetitions", value])

        assert result.exit_code == 1
        assert "repetitions" in result.output
        assert "greater than or equal to 1" in result.output


class TestRunHoldsTheInstallation:
    """A top-level `fabricgym run` holds the run lock and the shared install lock."""

    def _invoke(self, monkeypatch, seen: list):
        from fabricgym._cli import run_execution
        from fabricgym._config.installation.api import current
        from fabricgym._config.installation.locks import InstallLock, RunLock

        bootstrap = current().bootstrap_dir

        def probe(**kwargs):
            import os

            from fabricgym._config.installation.versions import PINNED_ENV

            lock = InstallLock(bootstrap)
            seen.append((RunLock(bootstrap).holder(), lock.try_exclusive()))
            lock.release()
            self.exported = (os.environ.get("FABRICGYM_BOOTSTRAP_DIR"), os.environ.get(PINNED_ENV))

        monkeypatch.setattr(run_execution, "execute_workload", probe)
        monkeypatch.setenv("FABRICGYM_DISABLE_COMPLETION_CHECK", "1")
        return runner.invoke(app, ["run", "traffic", "--topology", "localhost"]), bootstrap

    def test_holds_both_locks_for_the_workload(self, monkeypatch):
        seen: list = []
        result, bootstrap = self._invoke(monkeypatch, seen)
        assert result.exit_code == 0, result.output
        ((holder, exclusive_free),) = seen
        assert holder is not None and exclusive_free is False
        # What the workload starts inherits the run's installation and version.
        assert self.exported == (str(bootstrap.resolve()), __version__)
        assert "FABRICGYM_PINNED_VERSION" not in os.environ

    def test_second_top_level_run_is_refused_but_a_child_is_not(self, monkeypatch):
        from fabricgym._config.installation.api import current
        from fabricgym._config.installation.locks import InstallLock, RunLock
        from fabricgym._config.installation.versions import PINNED_ENV

        seen: list = []
        bootstrap = current().bootstrap_dir
        with RunLock(bootstrap, "c1"), InstallLock(bootstrap).shared():  # the first run
            result, _ = self._invoke(monkeypatch, seen)
            assert result.exit_code == 1, result.output
            assert (
                "Run c1 is in progress; wait for it to finish before starting another."
                in result.output
            )
            assert seen == []
            monkeypatch.setenv(PINNED_ENV, __version__)
            result, _ = self._invoke(monkeypatch, seen)
            assert result.exit_code == 0, result.output
            assert seen == [("c1", False)]
