"""Unit tests for logging configuration."""

import logging
from unittest.mock import Mock, patch

from fabricgym._utils.logging import configure_logging, get_logger


class TestConfigureLogging:
    """Test configure_logging function."""

    @patch("structlog.configure")
    @patch("logging.basicConfig")
    def test_configures_with_default_settings(self, mock_basicConfig, mock_structlog_configure):
        """Test that logging is configured with default INFO level and human-readable output."""
        configure_logging()

        # Check that stdlib logging was configured
        mock_basicConfig.assert_called_once()
        call_kwargs = mock_basicConfig.call_args[1]
        assert call_kwargs["level"] == logging.INFO

        # Check that structlog was configured
        mock_structlog_configure.assert_called_once()

    @patch("structlog.configure")
    @patch("logging.basicConfig")
    def test_configures_with_debug_level(self, mock_basicConfig, mock_structlog_configure):
        """Test that DEBUG level is applied correctly."""
        configure_logging(level="DEBUG")

        call_kwargs = mock_basicConfig.call_args[1]
        assert call_kwargs["level"] == logging.DEBUG

    @patch("structlog.configure")
    @patch("logging.basicConfig")
    def test_configures_with_warning_level(self, mock_basicConfig, mock_structlog_configure):
        """Test that WARNING level is applied correctly."""
        configure_logging(level="WARNING")

        call_kwargs = mock_basicConfig.call_args[1]
        assert call_kwargs["level"] == logging.WARNING

    @patch("structlog.configure")
    @patch("logging.basicConfig")
    def test_configures_with_json_output(self, mock_basicConfig, mock_structlog_configure):
        """Test that JSON output mode is configured."""
        configure_logging(json_output=True)

        # Verify structlog.configure was called
        mock_structlog_configure.assert_called_once()

        # Check that processors were configured (JSONRenderer should be used)
        call_kwargs = mock_structlog_configure.call_args[1]
        processors = call_kwargs["processors"]

        # With json_output=True, should include JSONRenderer
        assert any(
            "JSONRenderer" in str(type(p)) or "JSONRenderer" in str(p) for p in processors
        ), "Expected JSONRenderer in processors for json_output=True"

    @patch("structlog.configure")
    @patch("logging.basicConfig")
    def test_configures_with_human_readable_output(
        self, mock_basicConfig, mock_structlog_configure
    ):
        """Test that human-readable output mode is configured."""
        configure_logging(json_output=False)

        # Verify structlog.configure was called
        mock_structlog_configure.assert_called_once()

        # Check that processors were configured (ConsoleRenderer should be used)
        call_kwargs = mock_structlog_configure.call_args[1]
        processors = call_kwargs["processors"]

        # With json_output=False, should include ConsoleRenderer
        assert any(
            "ConsoleRenderer" in str(type(p)) or "ConsoleRenderer" in str(p) for p in processors
        ), "Expected ConsoleRenderer in processors for json_output=False"

    @patch("structlog.dev.ConsoleRenderer")
    @patch("structlog.configure")
    @patch("logging.basicConfig")
    def test_console_renderer_colors_off_when_stdout_not_a_tty(
        self, mock_basicConfig, mock_structlog_configure, mock_renderer
    ):
        """Redirected logs (`> run.log`, nohup) must not contain ANSI codes."""
        with patch("sys.stdout") as mock_stdout:
            mock_stdout.isatty.return_value = False
            configure_logging(json_output=False)

        mock_renderer.assert_called_once_with(colors=False)

    @patch("structlog.dev.ConsoleRenderer")
    @patch("structlog.configure")
    @patch("logging.basicConfig")
    def test_console_renderer_colors_on_when_stdout_is_a_tty(
        self, mock_basicConfig, mock_structlog_configure, mock_renderer
    ):
        """Interactive terminals keep colored output."""
        with patch("sys.stdout") as mock_stdout:
            mock_stdout.isatty.return_value = True
            configure_logging(json_output=False)

        mock_renderer.assert_called_once_with(colors=True)

    @patch("structlog.configure")
    @patch("logging.basicConfig")
    def test_case_insensitive_log_level(self, mock_basicConfig, mock_structlog_configure):
        """Test that log level is case-insensitive."""
        # Test lowercase
        configure_logging(level="debug")
        call_kwargs = mock_basicConfig.call_args[1]
        assert call_kwargs["level"] == logging.DEBUG

        # Test mixed case
        configure_logging(level="WaRnInG")
        call_kwargs = mock_basicConfig.call_args[1]
        assert call_kwargs["level"] == logging.WARNING


class TestGetLogger:
    """Test get_logger function."""

    @patch("structlog.get_logger")
    def test_get_logger_without_name(self, mock_get_logger):
        """Test getting logger without a name."""
        mock_logger = Mock()
        mock_get_logger.return_value = mock_logger

        logger = get_logger()

        mock_get_logger.assert_called_once_with()
        assert logger == mock_logger

    @patch("structlog.get_logger")
    def test_get_logger_with_name(self, mock_get_logger):
        """Test getting logger with a specific name."""
        mock_logger = Mock()
        mock_get_logger.return_value = mock_logger

        logger = get_logger("fabricgym.test")

        mock_get_logger.assert_called_once_with("fabricgym.test")
        assert logger == mock_logger

    @patch("structlog.get_logger")
    def test_get_logger_with_module_name(self, mock_get_logger):
        """Test getting logger with __name__ convention."""
        mock_logger = Mock()
        mock_get_logger.return_value = mock_logger

        logger = get_logger(__name__)

        mock_get_logger.assert_called_once_with(__name__)
        assert logger == mock_logger
