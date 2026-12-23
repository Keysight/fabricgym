"""Unit tests for Docker utilities."""

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from fabricgym._utils.docker import (
    DockerError,
    docker_copy_to_container,
    docker_exec,
    get_container_ip,
)


class TestDockerExec:
    """Test docker_exec function."""

    @patch("subprocess.run")
    def test_successful_command(self, mock_run):
        """Test successful Docker exec."""
        mock_run.return_value = subprocess.CompletedProcess(
            args=["docker", "exec", "container1", "sh", "-c", "hostname"],
            returncode=0,
            stdout="container1\n",
            stderr="",
        )

        result = docker_exec("container1", "hostname")

        assert result.returncode == 0
        assert result.stdout == "container1\n"

    @patch("subprocess.run")
    def test_command_failure_with_check(self, mock_run):
        """Test failed command with check=True raises DockerError."""
        mock_run.return_value = subprocess.CompletedProcess(
            args=["docker", "exec", "container1", "sh", "-c", "false"],
            returncode=1,
            stdout="",
            stderr="error\n",
        )

        with pytest.raises(DockerError) as exc_info:
            docker_exec("container1", "false", check=True)

        assert "failed" in str(exc_info.value).lower()


class TestDockerExecWorkdir:
    """Test docker_exec with workdir parameter."""

    @patch("subprocess.run")
    def test_docker_exec_with_workdir(self, mock_run):
        """Test docker exec with custom working directory."""
        mock_run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="output\n", stderr=""
        )

        result = docker_exec("container1", "pwd", workdir="/tmp")

        assert result.returncode == 0
        # Verify -w flag was used
        call_args = mock_run.call_args[0][0]
        assert "-w" in call_args
        assert "/tmp" in call_args


class TestDockerExecTimeout:
    """Test docker_exec timeout handling."""

    @patch("subprocess.run")
    def test_timeout_with_check_raises_docker_error(self, mock_run):
        """Test that DockerError is raised on timeout when check=True."""
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="docker", timeout=5)

        with pytest.raises(DockerError) as exc_info:
            docker_exec("container1", "sleep 10", timeout=5, check=True)

        assert "timed out" in str(exc_info.value).lower()

    @patch("subprocess.run")
    def test_timeout_without_check_raises_timeout_expired(self, mock_run):
        """Test that TimeoutExpired is raised when check=False."""
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="docker", timeout=5)

        with pytest.raises(subprocess.TimeoutExpired):
            docker_exec("container1", "sleep 10", timeout=5, check=False)


class TestDockerCopyToContainer:
    """Test docker_copy_to_container function."""

    @patch("subprocess.run")
    def test_successful_copy(self, mock_run):
        """Test successful file copy to container."""
        mock_run.return_value = subprocess.CompletedProcess(
            args=["docker", "cp"], returncode=0, stdout="", stderr=""
        )

        import tempfile

        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(b"test content")

        try:
            docker_copy_to_container("container1", tmp_path, "/tmp/script.py")

            # Should call docker cp
            mock_run.assert_called_once()
            call_args = mock_run.call_args[0][0]
            assert "docker" in call_args
            assert "cp" in call_args
            assert str(tmp_path) in call_args
            assert "container1:/tmp/script.py" in call_args
        finally:
            tmp_path.unlink()

    def test_raises_when_local_file_missing(self):
        """Test that DockerError is raised when local file doesn't exist."""
        fake_path = Path("/nonexistent/file.txt")

        with pytest.raises(DockerError) as exc_info:
            docker_copy_to_container("container1", fake_path, "/tmp/file.txt")

        assert "Local file not found" in str(exc_info.value)

    @patch("subprocess.run")
    def test_raises_on_copy_failure(self, mock_run):
        """Test that DockerError is raised when docker cp fails."""
        mock_run.return_value = subprocess.CompletedProcess(
            args=["docker", "cp"],
            returncode=1,
            stdout="",
            stderr="Error: No such container: container1\n",
        )

        import tempfile

        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp_path = Path(tmp.name)

        try:
            with pytest.raises(DockerError) as exc_info:
                docker_copy_to_container("container1", tmp_path, "/tmp/file.txt")

            assert "Failed to copy" in str(exc_info.value)
            assert "No such container" in str(exc_info.value)
        finally:
            tmp_path.unlink()

    @patch("subprocess.run")
    def test_timeout_raises_docker_error(self, mock_run):
        """Test that DockerError is raised on timeout."""
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="docker cp", timeout=30)

        import tempfile

        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp_path = Path(tmp.name)

        try:
            with pytest.raises(DockerError) as exc_info:
                docker_copy_to_container("container1", tmp_path, "/tmp/file.txt", timeout=30)

            assert "timed out" in str(exc_info.value).lower()
        finally:
            tmp_path.unlink()


class TestGetContainerIP:
    """Test get_container_ip function."""

    @patch("fabricgym._utils.docker.docker_exec")
    def test_ip_found(self, mock_docker_exec):
        """Test successful IP discovery."""
        mock_docker_exec.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="10.0.1.1\n", stderr=""
        )

        ip = get_container_ip("container1")

        assert ip == "10.0.1.1"

    @patch("fabricgym._utils.docker.docker_exec")
    def test_no_ip(self, mock_docker_exec):
        """Test when container has no IP."""
        mock_docker_exec.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )

        ip = get_container_ip("container1")

        assert ip is None
