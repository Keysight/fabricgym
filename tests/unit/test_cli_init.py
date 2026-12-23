"""
Tests for CLI setup verify command.

Tests environment validation and setup functionality.
"""

import sys
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from fabricgym._cli.setup import (
    ValidationResult,
    check_containerlab,
    check_docker,
    check_python_deps,
    check_uv,
    check_virtualenv,
    setup_app,
)


def test_validation_result_creation():
    """Test ValidationResult creation."""
    result = ValidationResult(name="Test", passed=True, message="Success", fix="Fix command")

    assert result.name == "Test"
    assert result.passed is True
    assert result.message == "Success"
    assert result.fix == "Fix command"


@patch("shutil.which")
@patch("subprocess.run")
def test_check_uv_success(mock_run, mock_which):
    """Test uv check when uv is installed and working."""
    mock_which.return_value = "/usr/local/bin/uv"
    mock_run.return_value = MagicMock(returncode=0, stdout="uv 0.9.18\n")

    result = check_uv()

    assert result.passed is True
    assert "uv 0.9.18" in result.message
    assert result.fix is None


@patch("shutil.which")
def test_check_uv_not_found(mock_which):
    """Test uv check when uv is not installed."""
    mock_which.return_value = None

    result = check_uv()

    assert result.passed is False
    assert "not found" in result.message
    assert result.fix is not None
    assert "brew install uv" in result.fix


def test_check_virtualenv_success():
    """Test virtualenv check when in a venv."""
    # The test itself runs in a venv (via uv run pytest)
    if hasattr(sys, "real_prefix") or (
        hasattr(sys, "base_prefix") and sys.base_prefix != sys.prefix
    ):
        result = check_virtualenv()
        assert result.passed is True
        assert "venv" in result.message.lower()
    else:
        pytest.skip("Not running in virtualenv")


@patch("shutil.which")
@patch("subprocess.run")
def test_check_docker_success(mock_run, mock_which):
    """Test Docker check when Docker is installed and running."""
    mock_which.return_value = "/usr/local/bin/docker"

    # Mock docker info (daemon check)
    mock_run.side_effect = [
        MagicMock(returncode=0, stdout="Server Version: 20.10.0"),  # docker info
        MagicMock(returncode=0, stdout="Docker version 20.10.0\n"),  # docker --version
    ]

    result = check_docker()

    assert result.passed is True
    assert "Docker version" in result.message
    assert "daemon running" in result.message


@patch("shutil.which")
def test_check_docker_not_installed(mock_which):
    """Test Docker check when Docker is not installed."""
    mock_which.return_value = None

    result = check_docker()

    assert result.passed is False
    assert "not found" in result.message
    assert "Docker Desktop" in result.fix


@patch("shutil.which")
@patch("subprocess.run")
def test_check_docker_daemon_not_running(mock_run, mock_which):
    """Test Docker check when Docker is installed but daemon not running."""
    mock_which.return_value = "/usr/local/bin/docker"
    mock_run.return_value = MagicMock(returncode=1, stderr="Cannot connect to daemon")

    result = check_docker()

    assert result.passed is False
    assert "not running" in result.message
    assert "Start Docker Desktop" in result.fix


@patch("shutil.which")
@patch("subprocess.run")
def test_check_containerlab_binary_found(mock_run, mock_which):
    """Test containerlab check when binary is installed."""
    mock_which.return_value = "/usr/local/bin/containerlab"
    mock_run.return_value = MagicMock(returncode=0, stdout="containerlab version 0.50.0\n")

    result = check_containerlab()

    assert result.passed is True
    assert "Using containerlab binary" in result.message


@patch("shutil.which")
@patch("subprocess.run")
def test_check_containerlab_docker_fallback(mock_run, mock_which):
    """Test containerlab check when only Docker is available."""

    # No containerlab binary, but docker available
    def which_side_effect(cmd):
        return "/usr/local/bin/docker" if cmd == "docker" else None

    mock_which.side_effect = which_side_effect
    mock_run.return_value = MagicMock(returncode=0)  # docker info succeeds

    result = check_containerlab()

    assert result.passed is True
    assert "Docker fallback" in result.message


def test_check_python_deps_success():
    """Test Python dependencies check when deps are installed."""
    # This test runs with dependencies installed
    result = check_python_deps()

    assert result.passed is True
    assert "Pydantic" in result.message


@patch("builtins.__import__")
def test_check_python_deps_missing(mock_import):
    """Test Python dependencies check when deps are missing."""
    mock_import.side_effect = ImportError("No module named 'pydantic'")

    result = check_python_deps()

    assert result.passed is False
    assert "Missing dependency" in result.message
    assert "uv sync" in result.fix


def test_validation_result_str():
    """Test ValidationResult string representation."""
    result = ValidationResult(name="Test Component", passed=True, message="Working correctly")

    assert result.name == "Test Component"
    assert str(result.message) == "Working correctly"


runner = CliRunner()

ALL_PASS = ValidationResult(name="X", passed=True, message="ok")
FAIL = ValidationResult(name="X", passed=False, message="broken", fix="fix it")


class TestSetupVerifyCommand:
    """CLI-level tests for `setup verify`."""

    @patch("fabricgym._cli.setup.check_uv", return_value=ALL_PASS)
    @patch("fabricgym._cli.setup.check_virtualenv", return_value=ALL_PASS)
    @patch("fabricgym._cli.setup.check_docker", return_value=ALL_PASS)
    @patch("fabricgym._cli.setup.check_docker_compose", return_value=ALL_PASS)
    @patch("fabricgym._cli.setup.check_containerlab", return_value=ALL_PASS)
    @patch("fabricgym._cli.setup.check_python_deps", return_value=ALL_PASS)
    def test_all_checks_pass_exits_0(self, *_mocks):
        result = runner.invoke(setup_app, ["verify"])
        assert result.exit_code == 0
        assert "All checks passed" in result.output

    @patch("fabricgym._cli.setup.check_uv", return_value=FAIL)
    @patch("fabricgym._cli.setup.check_virtualenv", return_value=ALL_PASS)
    @patch("fabricgym._cli.setup.check_docker", return_value=ALL_PASS)
    @patch("fabricgym._cli.setup.check_docker_compose", return_value=ALL_PASS)
    @patch("fabricgym._cli.setup.check_containerlab", return_value=ALL_PASS)
    @patch("fabricgym._cli.setup.check_python_deps", return_value=ALL_PASS)
    def test_failed_check_exits_1(self, *_mocks):
        result = runner.invoke(setup_app, ["verify"])
        assert result.exit_code == 1
        assert "1 check(s) failed" in result.output

    @patch("fabricgym._cli.setup.check_uv", return_value=FAIL)
    @patch("fabricgym._cli.setup.check_virtualenv", return_value=FAIL)
    @patch("fabricgym._cli.setup.check_docker", return_value=ALL_PASS)
    @patch("fabricgym._cli.setup.check_docker_compose", return_value=ALL_PASS)
    @patch("fabricgym._cli.setup.check_containerlab", return_value=ALL_PASS)
    @patch("fabricgym._cli.setup.check_python_deps", return_value=ALL_PASS)
    def test_multiple_failures_reported(self, *_mocks):
        result = runner.invoke(setup_app, ["verify"])
        assert result.exit_code == 1
        assert "2 check(s) failed" in result.output

    @patch("fabricgym._cli.setup.check_uv", return_value=ALL_PASS)
    @patch("fabricgym._cli.setup.check_virtualenv", return_value=ALL_PASS)
    @patch("fabricgym._cli.setup.check_docker", return_value=ALL_PASS)
    @patch("fabricgym._cli.setup.check_docker_compose", return_value=ALL_PASS)
    @patch("fabricgym._cli.setup.check_containerlab", return_value=FAIL)
    @patch("fabricgym._cli.setup.check_python_deps", return_value=ALL_PASS)
    def test_failed_check_shows_fix(self, *_mocks):
        result = runner.invoke(setup_app, ["verify"])
        assert result.exit_code == 1
        assert "fix it" in result.output
