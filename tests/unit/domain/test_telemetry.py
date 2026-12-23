"""Unit tests for TelemetryConfig domain model."""

import pytest
from pydantic import ValidationError

from fabricgym._domain.telemetry import TelemetryConfig


class TestTelemetryConfigDefaults:
    """Test TelemetryConfig default values."""

    def test_creates_with_defaults(self):
        """Test creating config with all defaults."""
        config = TelemetryConfig()

        assert config.enabled is True
        assert config.prometheus_url == "http://localhost:9090"
        assert config.scrape_interval_sec == 1


class TestTelemetryConfigURLValidation:
    """Test URL validation."""

    def test_accepts_valid_http_url(self):
        """Test that valid HTTP URLs are accepted."""
        config = TelemetryConfig(prometheus_url="http://prometheus.example.com:9090")

        assert config.prometheus_url == "http://prometheus.example.com:9090"

    def test_accepts_valid_https_url(self):
        """Test that valid HTTPS URLs are accepted."""
        config = TelemetryConfig(prometheus_url="https://prometheus.example.com:9090")

        assert config.prometheus_url == "https://prometheus.example.com:9090"

    def test_rejects_url_without_scheme(self):
        """Test that URLs without http:// or https:// are rejected."""
        with pytest.raises(ValidationError) as exc_info:
            TelemetryConfig(
                prometheus_url="localhost:9090"  # Missing http://
            )

        assert "http://" in str(exc_info.value) or "https://" in str(exc_info.value)

    def test_rejects_invalid_url_scheme(self):
        """Test that non-HTTP schemes are rejected."""
        with pytest.raises(ValidationError) as exc_info:
            TelemetryConfig(prometheus_url="ftp://localhost:9090")

        assert "http://" in str(exc_info.value) or "https://" in str(exc_info.value)

    def test_removes_trailing_slash_from_url(self):
        """Test that trailing slashes are removed from URLs."""
        config = TelemetryConfig(prometheus_url="http://localhost:9090/")

        assert config.prometheus_url == "http://localhost:9090"


class TestTelemetryConfigValidation:
    """Test TelemetryConfig.validate() method."""

    def test_valid_config_has_no_errors(self):
        """Test that valid config returns no errors."""
        config = TelemetryConfig(
            enabled=True,
            prometheus_url="http://localhost:9090",
        )

        errors = config.validate_config()

        assert errors == []
        assert len(errors) == 0

    def test_validate_method_checks_enabled_services(self):
        """Test that validate() performs business logic checks."""
        # The validate() method checks if URLs are present when services are enabled
        # Note: Pydantic already validates URL format via pattern, so we test the logic

        # Valid config passes validation
        config = TelemetryConfig(enabled=True)
        errors = config.validate_config()
        assert errors == []

    def test_validate_allows_disabled_services(self):
        """Test that validate() allows disabled services."""
        config = TelemetryConfig(enabled=False)

        errors = config.validate_config()

        # No errors when services are disabled
        assert errors == []


class TestTelemetryConfigFieldValidation:
    """Test Pydantic field validation."""

    def test_scrape_interval_must_be_positive(self):
        """Test that scrape interval must be >= 1."""
        # Valid: 1 second
        config = TelemetryConfig(scrape_interval_sec=1)
        assert config.scrape_interval_sec == 1

        # Invalid: 0
        with pytest.raises(ValidationError):
            TelemetryConfig(scrape_interval_sec=0)

        # Invalid: negative
        with pytest.raises(ValidationError):
            TelemetryConfig(scrape_interval_sec=-1)

    def test_scrape_interval_maximum_is_60(self):
        """Test that scrape interval cannot exceed 60 seconds."""
        # Valid: 60 seconds
        config = TelemetryConfig(scrape_interval_sec=60)
        assert config.scrape_interval_sec == 60

        # Invalid: > 60
        with pytest.raises(ValidationError):
            TelemetryConfig(scrape_interval_sec=61)
