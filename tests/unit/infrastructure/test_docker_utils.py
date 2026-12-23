"""Unit tests for docker_utils."""

import subprocess
from unittest.mock import Mock, patch

from fabricgym._infrastructure.docker_utils import detect_docker_compose, has_legacy_docker_compose


class TestDetectDockerCompose:
    """Test docker compose command detection."""

    @patch("subprocess.run")
    def test_detect_modern_docker_compose(self, mock_run):
        """Test detection of modern 'docker compose' plugin."""
        mock_run.return_value = Mock(
            returncode=0, stdout="Docker Compose version v2.39.2-desktop.1"
        )

        result = detect_docker_compose()

        assert result is not None
        assert result.cmd == ["docker", "compose"]
        assert "v2.39" in result.version

        # Verify we tried the modern command
        mock_run.assert_called_once()
        call_args = mock_run.call_args[0][0]
        assert call_args == ["docker", "compose", "version"]

    @patch("subprocess.run")
    def test_detect_returns_none_when_not_available(self, mock_run):
        """Test returns None when docker compose plugin is not available."""
        mock_run.side_effect = subprocess.CalledProcessError(1, ["docker", "compose"])

        result = detect_docker_compose()

        assert result is None
        mock_run.assert_called_once()

    @patch("subprocess.run")
    def test_detect_returns_none_on_timeout(self, mock_run):
        """Test returns None when docker compose times out."""
        mock_run.side_effect = subprocess.TimeoutExpired(["docker", "compose"], timeout=2)

        result = detect_docker_compose()

        assert result is None

    @patch("subprocess.run")
    def test_detect_returns_none_on_file_not_found(self, mock_run):
        """Test returns None when docker binary not found."""
        mock_run.side_effect = FileNotFoundError("docker not found")

        result = detect_docker_compose()

        assert result is None

    @patch("subprocess.run")
    def test_detect_does_not_try_legacy(self, mock_run):
        """Test that detect_docker_compose never tries 'docker-compose'."""
        mock_run.side_effect = subprocess.CalledProcessError(1, ["docker", "compose"])

        detect_docker_compose()

        # Should only call once (modern), never try legacy
        mock_run.assert_called_once()
        call_args = mock_run.call_args[0][0]
        assert call_args == ["docker", "compose", "version"]

    @patch("subprocess.run")
    def test_command_usage_in_subprocess(self, mock_run):
        """Test that detected command can be used directly in subprocess calls."""
        mock_run.return_value = Mock(returncode=0, stdout="Docker Compose version v2.0.0")

        cmd_info = detect_docker_compose()
        assert cmd_info is not None

        # Reset mock for actual usage
        mock_run.reset_mock()
        mock_run.return_value = Mock(returncode=0, stdout="")

        # Use detected command
        subprocess.run([*cmd_info.cmd, "up", "-d"])

        # Verify command was used correctly
        call_args = mock_run.call_args[0][0]
        assert call_args[:2] == ["docker", "compose"]
        assert "up" in call_args
        assert "-d" in call_args


class TestHasLegacyDockerCompose:
    """Test legacy docker-compose detection."""

    @patch("subprocess.run")
    def test_returns_true_when_legacy_available(self, mock_run):
        """Test returns True when docker-compose binary is available."""
        mock_run.return_value = Mock(returncode=0, stdout="docker-compose version 1.29.0")

        assert has_legacy_docker_compose() is True

        call_args = mock_run.call_args[0][0]
        assert call_args == ["docker-compose", "--version"]

    @patch("subprocess.run")
    def test_returns_false_when_not_available(self, mock_run):
        """Test returns False when docker-compose binary is not found."""
        mock_run.side_effect = FileNotFoundError("docker-compose not found")

        assert has_legacy_docker_compose() is False

    @patch("subprocess.run")
    def test_returns_false_on_nonzero_exit(self, mock_run):
        """Test returns False when docker-compose exits with error."""
        mock_run.side_effect = subprocess.CalledProcessError(1, ["docker-compose"])

        assert has_legacy_docker_compose() is False

    @patch("subprocess.run")
    def test_returns_false_on_timeout(self, mock_run):
        """Test returns False when docker-compose times out."""
        mock_run.side_effect = subprocess.TimeoutExpired(["docker-compose"], timeout=2)

        assert has_legacy_docker_compose() is False
