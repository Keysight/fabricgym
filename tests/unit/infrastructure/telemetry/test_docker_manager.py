"""Unit tests for DockerComposeManager."""

import subprocess
from unittest.mock import Mock, patch

import pytest

from fabricgym._infrastructure.docker_utils import DockerComposeCommand
from fabricgym._infrastructure.telemetry.docker_manager import DockerComposeManager, TelemetryError


@pytest.fixture(autouse=True)
def _no_other_stacks(monkeypatch):
    """These tests mock every subprocess call as the compose call; the host
    holds no other stack, so the project is this installation's
    (test_compose_project.py covers the lookup against a fake Docker)."""
    monkeypatch.setattr(
        "fabricgym._infrastructure.telemetry.docker_manager._compose_containers",
        lambda *filters: [],
    )


@pytest.fixture
def compose_dir(tmp_path):
    """Create a temporary directory with docker-compose.yml."""
    compose_file = tmp_path / "docker-compose.yml"
    compose_file.write_text("version: '3'\nservices:\n  test: {image: alpine}")
    return tmp_path


@pytest.fixture
def mock_docker_compose_detection():
    """Mock docker compose detection to return modern 'docker compose' by default."""
    with patch(
        "fabricgym._infrastructure.telemetry.docker_manager.detect_docker_compose"
    ) as mock_detect:
        mock_detect.return_value = DockerComposeCommand(
            cmd=["docker", "compose"], version="Docker Compose version v2.0.0"
        )
        yield mock_detect


class TestDockerComposeManager:
    """Test DockerComposeManager."""

    def test_init_with_valid_compose_file(self, compose_dir, mock_docker_compose_detection):
        """Test initialization with valid docker-compose.yml."""
        manager = DockerComposeManager(compose_dir)
        assert manager.project_dir == compose_dir
        assert manager.compose_file.exists()
        assert manager.compose_cmd == ["docker", "compose"]

    def test_init_without_compose_file(self, tmp_path, mock_docker_compose_detection):
        """Test initialization fails if docker-compose.yml missing."""
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()

        with pytest.raises(ValueError) as exc_info:
            DockerComposeManager(empty_dir)

        assert "not found" in str(exc_info.value)

    def test_init_without_docker_compose(self, compose_dir):
        """Test initialization fails if docker compose not available."""
        with (
            patch(
                "fabricgym._infrastructure.telemetry.docker_manager.detect_docker_compose"
            ) as mock_detect,
            patch(
                "fabricgym._infrastructure.telemetry.docker_manager.has_legacy_docker_compose"
            ) as mock_legacy,
        ):
            mock_detect.return_value = None
            mock_legacy.return_value = False

            with pytest.raises(TelemetryError) as exc_info:
                DockerComposeManager(compose_dir)

            assert "'docker compose' not found" in str(exc_info.value)

    def test_init_with_only_legacy_docker_compose(self, compose_dir):
        """Test initialization fails with clear message when only legacy docker-compose is found."""
        with (
            patch(
                "fabricgym._infrastructure.telemetry.docker_manager.detect_docker_compose"
            ) as mock_detect,
            patch(
                "fabricgym._infrastructure.telemetry.docker_manager.has_legacy_docker_compose"
            ) as mock_legacy,
        ):
            mock_detect.return_value = None
            mock_legacy.return_value = True

            with pytest.raises(TelemetryError) as exc_info:
                DockerComposeManager(compose_dir)

            assert "legacy" in str(exc_info.value).lower()
            assert "docker compose" in str(exc_info.value)

    @patch("subprocess.run")
    def test_up_success(self, mock_run, compose_dir, mock_docker_compose_detection):
        """Test successful docker compose up."""
        mock_run.return_value = Mock(returncode=0, stdout="", stderr="")

        manager = DockerComposeManager(compose_dir)
        manager.up()

        # Verify docker compose up -d was called
        mock_run.assert_called_once()
        call_args = mock_run.call_args[0][0]
        assert "compose" in call_args  # Works for both 'docker compose' and 'docker-compose'
        assert "up" in call_args
        assert "-d" in call_args
        assert call_args[call_args.index("-p") + 1] == manager.own_project

    @patch("subprocess.run")
    def test_up_failure_raises(self, mock_run, compose_dir, mock_docker_compose_detection):
        """Test docker compose up failure raises TelemetryError."""
        mock_run.side_effect = subprocess.CalledProcessError(
            1, ["docker", "compose"], stderr="Service failed"
        )

        manager = DockerComposeManager(compose_dir)

        with pytest.raises(TelemetryError) as exc_info:
            manager.up()

        assert "Failed to start" in str(exc_info.value)

    @patch("subprocess.run")
    def test_down_success(self, mock_run, compose_dir, mock_docker_compose_detection):
        """Test successful docker compose down."""
        mock_run.return_value = Mock(returncode=0, stdout="", stderr="")

        manager = DockerComposeManager(compose_dir)
        manager.down()

        mock_run.assert_called_once()
        call_args = mock_run.call_args[0][0]
        assert "down" in call_args

    @patch("subprocess.run")
    def test_down_with_volumes(self, mock_run, compose_dir, mock_docker_compose_detection):
        """Test docker compose down with volume removal."""
        mock_run.return_value = Mock(returncode=0, stdout="", stderr="")

        manager = DockerComposeManager(compose_dir)
        manager.down(remove_volumes=True)

        call_args = mock_run.call_args[0][0]
        assert "-v" in call_args

    @patch("subprocess.run")
    def test_ps_success(self, mock_run, compose_dir, mock_docker_compose_detection):
        """Test docker compose ps returns service list."""
        # Simulate docker compose ps --format json output (one JSON per line)
        mock_run.return_value = Mock(
            returncode=0,
            stdout='{"Name":"test_prometheus","State":"running"}\n{"Name":"test_fabricgym_exporter","State":"running"}\n',
            stderr="",
        )

        manager = DockerComposeManager(compose_dir)
        services = manager.ps()

        assert len(services) == 2
        assert services[0]["Name"] == "test_prometheus"
        assert services[1]["State"] == "running"

    @patch("subprocess.run")
    def test_ps_empty(self, mock_run, compose_dir, mock_docker_compose_detection):
        """Test docker compose ps with no services."""
        mock_run.return_value = Mock(returncode=0, stdout="", stderr="")

        manager = DockerComposeManager(compose_dir)
        services = manager.ps()

        assert services == []

    @patch("subprocess.run")
    def test_restart_all_services(self, mock_run, compose_dir, mock_docker_compose_detection):
        """Test restarting all services."""
        mock_run.return_value = Mock(returncode=0, stdout="", stderr="")

        manager = DockerComposeManager(compose_dir)
        manager.restart()

        call_args = mock_run.call_args[0][0]
        assert "restart" in call_args
        # No specific service specified

    @patch("subprocess.run")
    def test_restart_specific_service(self, mock_run, compose_dir, mock_docker_compose_detection):
        """Test restarting specific service."""
        mock_run.return_value = Mock(returncode=0, stdout="", stderr="")

        manager = DockerComposeManager(compose_dir)
        manager.restart(service="prometheus")

        call_args = mock_run.call_args[0][0]
        assert "restart" in call_args
        assert "prometheus" in call_args

    @patch("subprocess.run")
    def test_down_failure_raises(self, mock_run, compose_dir, mock_docker_compose_detection):
        """Test docker compose down failure raises TelemetryError."""
        mock_run.side_effect = subprocess.CalledProcessError(
            1, ["docker", "compose"], stderr="Failed to stop"
        )

        manager = DockerComposeManager(compose_dir)

        with pytest.raises(TelemetryError) as exc_info:
            manager.down()

        assert "Failed to stop" in str(exc_info.value)

    @patch("subprocess.run")
    def test_ps_failure_raises(self, mock_run, compose_dir, mock_docker_compose_detection):
        """Test docker compose ps failure raises TelemetryError."""
        mock_run.side_effect = subprocess.CalledProcessError(
            1, ["docker", "compose"], stderr="Docker not running"
        )

        manager = DockerComposeManager(compose_dir)

        with pytest.raises(TelemetryError) as exc_info:
            manager.ps()

        assert "Failed to get docker-compose status" in str(exc_info.value)

    @patch("subprocess.run")
    def test_restart_failure_raises(self, mock_run, compose_dir, mock_docker_compose_detection):
        """Test docker compose restart failure raises TelemetryError."""
        mock_run.side_effect = subprocess.CalledProcessError(
            1, ["docker", "compose"], stderr="Service not found"
        )

        manager = DockerComposeManager(compose_dir)

        with pytest.raises(TelemetryError) as exc_info:
            manager.restart()

        assert "Failed to restart" in str(exc_info.value)

    @patch("subprocess.run")
    def test_up_with_env(self, mock_run, compose_dir, mock_docker_compose_detection):
        """Test docker compose up passes environment variables."""
        mock_run.return_value = Mock(returncode=0, stdout="", stderr="")

        manager = DockerComposeManager(compose_dir)
        manager.up(env={"FABRICGYM_EXPORTER_PORT": "9999"})

        mock_run.assert_called_once()
        call_kwargs = mock_run.call_args[1]
        assert "env" in call_kwargs
        assert call_kwargs["env"]["FABRICGYM_EXPORTER_PORT"] == "9999"
        assert "PATH" in call_kwargs["env"]

    @patch("subprocess.run")
    def test_up_without_env(self, mock_run, compose_dir, mock_docker_compose_detection):
        """Without caller env, only the results package variable is added."""
        mock_run.return_value = Mock(returncode=0, stdout="", stderr="")

        manager = DockerComposeManager(compose_dir)
        manager.up()

        mock_run.assert_called_once()
        call_kwargs = mock_run.call_args[1]
        assert call_kwargs["env"]["FABRICGYM_RESULTS_PKG"]


class TestCheckPorts:
    """Test DockerComposeManager.check_ports()."""

    def test_no_conflicts_returns_empty(self):
        """Test check_ports returns empty list when all ports are free."""
        with patch(
            "fabricgym._infrastructure.telemetry.docker_manager.socket.socket"
        ) as mock_socket:
            mock_sock = Mock()
            mock_socket.return_value.__enter__ = Mock(return_value=mock_sock)
            mock_socket.return_value.__exit__ = Mock(return_value=False)
            mock_sock.bind.return_value = None

            conflicts = DockerComposeManager.check_ports(
                {"prometheus": 9090, "fabricgym_exporter": 9108}
            )
            assert conflicts == []

    def test_conflict_detected(self):
        """Test check_ports reports conflicts when port is in use."""
        with patch(
            "fabricgym._infrastructure.telemetry.docker_manager.socket.socket"
        ) as mock_socket:
            mock_sock = Mock()
            mock_socket.return_value.__enter__ = Mock(return_value=mock_sock)
            mock_socket.return_value.__exit__ = Mock(return_value=False)
            mock_sock.bind.side_effect = [OSError("Address already in use"), None]

            conflicts = DockerComposeManager.check_ports(
                {"prometheus": 9090, "fabricgym_exporter": 9108}
            )
            assert len(conflicts) == 1
            assert "9090" in conflicts[0]
            assert "prometheus" in conflicts[0]

    def test_multiple_conflicts(self):
        """Test check_ports reports all conflicts."""
        with patch(
            "fabricgym._infrastructure.telemetry.docker_manager.socket.socket"
        ) as mock_socket:
            mock_sock = Mock()
            mock_socket.return_value.__enter__ = Mock(return_value=mock_sock)
            mock_socket.return_value.__exit__ = Mock(return_value=False)
            mock_sock.bind.side_effect = OSError("Address already in use")

            conflicts = DockerComposeManager.check_ports(
                {"prometheus": 9090, "fabricgym_exporter": 9108}
            )
            assert len(conflicts) == 2

    def test_empty_ports_returns_empty(self):
        """Test check_ports with no ports returns empty list."""
        conflicts = DockerComposeManager.check_ports({})
        assert conflicts == []
