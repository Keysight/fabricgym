"""Unit tests for cleanup CLI commands."""

from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import pytest
import yaml
from typer.testing import CliRunner

from fabricgym._cli.telemetry import telemetry_app

pytestmark = pytest.mark.usefixtures("cwd_workspace")

runner = CliRunner()


# ---------------------------------------------------------------------------
# detect_* function tests
# ---------------------------------------------------------------------------


class TestDetectTelemetry:
    """Test telemetry detection."""

    def test_detect_running_services(self, tmp_path, monkeypatch):
        """Test detecting running telemetry services."""
        monkeypatch.chdir(tmp_path)
        from fabricgym._cli._teardown_helpers import detect_telemetry

        mock_manager = Mock()
        mock_manager.ps.return_value = [
            {"Name": "prometheus", "State": "running"},
            {"Name": "fabricgym_exporter", "State": "running"},
        ]

        with patch(
            "fabricgym._infrastructure.telemetry.DockerComposeManager",
            return_value=mock_manager,
        ):
            result = detect_telemetry()

        assert len(result) == 2

    def test_detect_no_services(self):
        """Test detection when telemetry not running."""
        from fabricgym._cli._teardown_helpers import detect_telemetry

        mock_manager = Mock()
        mock_manager.ps.return_value = []

        with patch(
            "fabricgym._infrastructure.telemetry.DockerComposeManager",
            return_value=mock_manager,
        ):
            result = detect_telemetry()

        assert result == []


class TestDetectPortForwards:
    """Test port forward detection."""

    def test_detect_running_forwards(self):
        """Test detecting running port forwards."""
        from fabricgym._cli._teardown_helpers import detect_port_forwards

        mock_tunnel = Mock()
        mock_tunnel.service = "prometheus"
        mock_tunnel.local_port = 9090

        mock_manager = Mock()
        mock_manager.status.return_value = [(mock_tunnel, True, "Running (PID: 123)")]

        with patch(
            "fabricgym._infrastructure.telemetry.PortForwardManager",
            return_value=mock_manager,
        ):
            result = detect_port_forwards()

        assert len(result) == 1
        assert result[0][1] is True


# ---------------------------------------------------------------------------
# Top-level cleanup command tests
#
# The top-level `cleanup` group is now registry-driven (one subcommand per
# registered cleanup action plus an `all` orchestrator). Structural coverage
# for the registry build lives in test_top_level_cleanup.py; per-area handler
# behavior is exercised by the per-subcommand classes below. The previous
# callback-based filtering tests (--clab/--tel/--web/etc.) tested a feature
# that no longer exists and have been removed.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Per-subcommand cleanup tests
# ---------------------------------------------------------------------------


class TestTelemetryCleanup:
    """Test 'fabricgym telemetry cleanup' command."""

    @patch("fabricgym._cli._teardown_helpers.detect_collector", return_value=[])
    @patch("fabricgym._cli._teardown_helpers.cleanup_port_forwards")
    @patch("fabricgym._cli._teardown_helpers.cleanup_telemetry")
    @patch("fabricgym._cli._teardown_helpers.detect_port_forwards")
    @patch("fabricgym._cli._teardown_helpers.detect_telemetry")
    def test_nothing_running(
        self, mock_detect_tel, mock_detect_fwd, mock_cleanup_tel, mock_cleanup_fwd, _collector
    ):
        """Test telemetry cleanup when nothing is running."""
        mock_detect_tel.return_value = []
        mock_detect_fwd.return_value = []

        result = runner.invoke(telemetry_app, ["cleanup"])

        assert result.exit_code == 0
        assert "No telemetry resources running" in result.stdout

    @patch("fabricgym._cli._teardown_helpers.detect_collector", return_value=[])
    @patch("fabricgym._cli._teardown_helpers.cleanup_telemetry")
    @patch("fabricgym._cli._teardown_helpers.detect_port_forwards")
    @patch("fabricgym._cli._teardown_helpers.detect_telemetry")
    def test_cleanup_with_yes(self, mock_detect_tel, mock_detect_fwd, mock_cleanup_tel, _collector):
        """Test telemetry cleanup --yes."""
        mock_detect_tel.return_value = [{"Name": "prometheus", "State": "running"}]
        mock_detect_fwd.return_value = []

        result = runner.invoke(telemetry_app, ["cleanup", "--yes"])

        assert result.exit_code == 0
        mock_cleanup_tel.assert_called_once()

    @patch("fabricgym._cli._teardown_helpers.detect_port_forwards", return_value=[])
    @patch("fabricgym._cli._teardown_helpers.detect_telemetry", return_value=[])
    def test_yes_removes_this_installations_collector_only(
        self, _detect_tel, _detect_fwd, tmp_path, monkeypatch
    ):
        """`cleanup telemetry` (and so `cleanup all`) ends this installation's
        collector, adopting a pre-label one by its mount, and leaves another
        user's running."""
        monkeypatch.chdir(tmp_path)
        from fabricgym._config.installation.identity import current_identity, identity_of
        from tests.unit.fake_docker import FakeContainer, FakeDocker

        project = tmp_path / "telemetry"
        project.mkdir()
        me = current_identity()
        other = identity_of(tmp_path / "bob" / ".fabricgym", user="bob")
        mine = FakeContainer(f"fabricgym-gnmic-{me.id8}", me.labels(component="gnmi-collector"))
        legacy = FakeContainer(
            "fabricgym-gnmic", {}, mounts={str(project / "gnmic.yaml"): "/app/gnmic.yaml"}
        )
        theirs = FakeContainer(
            f"fabricgym-gnmic-{other.id8}", other.labels(component="gnmi-collector")
        )
        docker = FakeDocker.of([mine, legacy, theirs], removable={mine.name, legacy.name}).install(
            monkeypatch
        )

        result = runner.invoke(telemetry_app, ["cleanup", "--yes", "--project-dir", str(project)])

        assert result.exit_code == 0, result.output
        assert sorted(docker.removed) == sorted([mine.name, legacy.name])
        assert mine.name in result.stdout

    @patch("fabricgym._cli._teardown_helpers.detect_port_forwards", return_value=[])
    @patch("fabricgym._cli._teardown_helpers.detect_telemetry", return_value=[])
    def test_another_users_collector_alone_is_nothing_to_clean(
        self, _detect_tel, _detect_fwd, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        from fabricgym._config.installation.identity import identity_of
        from tests.unit.fake_docker import FakeContainer, FakeDocker

        other = identity_of(tmp_path / "bob" / ".fabricgym", user="bob")
        theirs = FakeContainer(
            f"fabricgym-gnmic-{other.id8}", other.labels(component="gnmi-collector")
        )
        docker = FakeDocker.of([theirs]).install(monkeypatch)

        result = runner.invoke(telemetry_app, ["cleanup", "--yes"])

        assert result.exit_code == 0, result.output
        assert "No telemetry resources running" in result.stdout
        assert docker.removal_calls == []

    def test_help_shows_options(self):
        """Test that cleanup --help shows expected options."""
        result = runner.invoke(telemetry_app, ["cleanup", "--help"])

        assert result.exit_code == 0
        assert "--yes" in result.stdout
        assert "--volumes" in result.stdout


# ---------------------------------------------------------------------------
# `cleanup topology` credential resolution
# ---------------------------------------------------------------------------


class TestCleanupTopologyCredentials:
    """`cleanup topology` should mirror `fabricgym run` precedence:
    --credentials > deployed.credentials (embedded) > settings (legacy fallback)."""

    def test_cleanup_topology_resolves_deployed_credentials(self, tmp_path, monkeypatch):
        """A deployed.yaml with `credentials: physical-lab` should trigger
        loading from fabric/credentials/physical-lab.yaml even without
        --credentials on the CLI."""
        from fabricgym._domain.fabric.credentials import CredentialStore
        from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

        cred_yaml = tmp_path / "fabric" / "credentials" / "physical-lab.yaml"
        cred_yaml.parent.mkdir(parents=True)
        cred_yaml.write_text(
            "file_kind: credentials\ncredentials:\n  c:\n    method: ssh_agent\n    username: u\n"
        )
        monkeypatch.chdir(tmp_path)

        deployed = DeployedTopology(
            name="t",
            state=DeploymentState.DEPLOYED,
            platform="physical",
            nodes=[],
            links=[],
            credentials="physical-lab",
        )
        deployed_path = tmp_path / "deployed.yaml"
        deployed_path.write_text(yaml.dump(deployed.model_dump(mode="json")))

        loaded_paths: list[Path] = []
        original_load = CredentialStore.load_yaml

        def spy_load(p):
            loaded_paths.append(Path(p))
            return original_load(p)

        monkeypatch.setattr(
            "fabricgym._domain.fabric.credentials.CredentialStore.load_yaml",
            spy_load,
        )
        # Don't try to actually destroy anything — _load_deployer returns a mock.
        fake_deployer = MagicMock()
        monkeypatch.setattr("fabricgym._cli.fabric._load_deployer", lambda *a, **kw: fake_deployer)

        from fabricgym._cli.fabric import fabric_app

        result = runner.invoke(fabric_app, ["cleanup", "--topology", str(deployed_path)])

        assert result.exit_code == 0, result.output
        assert any(p.name == "physical-lab.yaml" for p in loaded_paths), (
            f"Expected CredentialStore.load_yaml to receive physical-lab.yaml; got {loaded_paths}"
        )
        # Deployer.destroy should still have been called.
        fake_deployer.destroy.assert_called_once()


# ---------------------------------------------------------------------------
# Helper function tests
# ---------------------------------------------------------------------------
