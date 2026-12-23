"""Unit tests for application exceptions."""

import pytest

from fabricgym._application.exceptions import (
    BandwidthMeasurementError,
    DeploymentError,
    ExecutionError,
    FabricGymError,
    TelemetryError,
    ValidationError,
    WorkloadError,
)


class TestValidationError:
    """Test ValidationError exception."""

    def test_creates_with_single_error(self):
        """Test ValidationError with a single error message."""
        errors = ["Topology must have at least 2 endpoints"]

        exc = ValidationError(errors)

        assert exc.errors == errors
        assert "Validation failed (1 errors)" in str(exc)
        assert "Topology must have at least 2 endpoints" in str(exc)

    def test_creates_with_multiple_errors(self):
        """Test ValidationError with multiple error messages."""
        errors = [
            "Topology must have at least 2 endpoints",
            "Workload message sizes must be positive",
            "Bandwidth must be measured",
        ]

        exc = ValidationError(errors)

        assert exc.errors == errors
        assert "Validation failed (3 errors)" in str(exc)
        assert all(err in str(exc) for err in errors)

    def test_can_be_raised_and_caught(self):
        """Test that ValidationError can be raised and caught."""
        errors = ["Test error"]

        with pytest.raises(ValidationError) as exc_info:
            raise ValidationError(errors)

        assert exc_info.value.errors == errors

    def test_inherits_from_fabricgym_error(self):
        """Test that ValidationError inherits from FabricGymError."""
        exc = ValidationError(["test"])

        assert isinstance(exc, FabricGymError)
        assert isinstance(exc, Exception)


class TestExceptionHierarchy:
    """Test exception class hierarchy."""

    def test_all_exceptions_inherit_from_fabricgym_error(self):
        """Test that all custom exceptions inherit from FabricGymError."""
        exceptions = [
            ValidationError(["test"]),
            DeploymentError("test"),
            WorkloadError("test"),
            TelemetryError("test"),
            ExecutionError("test"),
            BandwidthMeasurementError("test"),
        ]

        for exc in exceptions:
            assert isinstance(exc, FabricGymError)
            assert isinstance(exc, Exception)

    def test_fabricgym_error_is_base_exception(self):
        """Test FabricGymError is the base class."""
        exc = FabricGymError("test")

        assert isinstance(exc, Exception)

    def test_exceptions_have_string_messages(self):
        """Test that exceptions can be created with string messages."""
        exc = DeploymentError("Containerlab failed to deploy")

        assert "Containerlab failed to deploy" in str(exc)
