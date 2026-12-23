"""Unit tests for environment validation utilities."""

import io
from unittest.mock import patch

from fabricgym._utils.environment import (
    check_environment,
    is_in_virtualenv,
    is_uv_available,
    warn_if_needed,
)


class TestVirtualenvDetection:
    """Test virtual environment detection."""

    @patch("sys.prefix", "/home/user/.venv/bin/python")
    @patch("sys.base_prefix", "/usr")
    def test_detects_virtualenv_when_prefixes_differ(self):
        """Test that virtualenv is detected when sys.prefix != sys.base_prefix."""
        # sys.prefix and sys.base_prefix are different
        assert is_in_virtualenv() is True

    @patch("sys.prefix", "/usr")
    @patch("sys.base_prefix", "/usr")
    def test_detects_no_virtualenv_when_prefixes_same(self):
        """Test that no virtualenv is detected when prefixes are the same."""
        # sys.prefix and sys.base_prefix are the same
        assert is_in_virtualenv() is False

    @patch("sys.real_prefix", "/usr", create=True)
    def test_detects_old_style_virtualenv(self):
        """Test detection of old-style virtualenv (has sys.real_prefix)."""
        # Old virtualenv sets real_prefix attribute
        assert is_in_virtualenv() is True


class TestUvDetection:
    """Test uv package manager detection."""

    @patch("shutil.which")
    def test_uv_available_when_found(self, mock_which):
        """Test that uv is detected when in PATH."""
        mock_which.return_value = "/usr/local/bin/uv"
        assert is_uv_available() is True
        mock_which.assert_called_once_with("uv")

    @patch("shutil.which")
    def test_uv_not_available_when_not_found(self, mock_which):
        """Test that uv is not detected when not in PATH."""
        mock_which.return_value = None
        assert is_uv_available() is False
        mock_which.assert_called_once_with("uv")


class TestCheckEnvironment:
    """Test environment check function."""

    @patch("fabricgym._utils.environment.is_in_virtualenv")
    @patch("fabricgym._utils.environment.is_uv_available")
    def test_ok_when_in_virtualenv(self, mock_uv, mock_venv):
        """Test that environment is OK when in virtualenv."""
        mock_venv.return_value = True
        mock_uv.return_value = True

        is_ok, warnings = check_environment()

        assert is_ok is True
        assert len(warnings) == 0

    @patch("fabricgym._utils.environment.is_in_virtualenv")
    @patch("fabricgym._utils.environment.is_uv_available")
    def test_warns_when_not_in_virtualenv_with_uv(self, mock_uv, mock_venv):
        """Test warnings when not in virtualenv but uv is available."""
        mock_venv.return_value = False
        mock_uv.return_value = True

        is_ok, warnings = check_environment()

        assert is_ok is False
        assert len(warnings) == 2
        # First warning about not being in venv
        assert "Not running in virtual environment" in warnings[0]
        # Second warning with uv quick fix
        assert "Quick fix with uv" in warnings[1]
        assert "uv sync" in warnings[1]
        assert "bin/fabricgym" in warnings[1]

    @patch("fabricgym._utils.environment.is_in_virtualenv")
    @patch("fabricgym._utils.environment.is_uv_available")
    def test_warns_when_not_in_virtualenv_without_uv(self, mock_uv, mock_venv):
        """Test warnings when not in virtualenv and uv is not available."""
        mock_venv.return_value = False
        mock_uv.return_value = False

        is_ok, warnings = check_environment()

        assert is_ok is False
        assert len(warnings) == 2
        # First warning about not being in venv
        assert "Not running in virtual environment" in warnings[0]
        # Second warning with uv installation instructions
        assert "Install uv" in warnings[1]
        assert "brew install uv" in warnings[1]


class TestWarnIfNeeded:
    """Test warn_if_needed function."""

    @patch("sys.stderr", new_callable=io.StringIO)
    @patch("fabricgym._utils.environment.check_environment")
    def test_prints_warnings_when_environment_not_ok(self, mock_check, mock_stderr):
        """Test that warnings are printed to stderr when environment is not OK."""
        mock_check.return_value = (False, ["⚠️  Warning 1\n", "⚠️  Warning 2\n"])

        warn_if_needed()

        output = mock_stderr.getvalue()
        assert "Warning 1" in output
        assert "Warning 2" in output

    @patch("sys.stderr", new_callable=io.StringIO)
    @patch("fabricgym._utils.environment.check_environment")
    def test_prints_nothing_when_environment_ok(self, mock_check, mock_stderr):
        """Test that nothing is printed when environment is OK."""
        mock_check.return_value = (True, [])

        warn_if_needed()

        output = mock_stderr.getvalue()
        assert output == ""
