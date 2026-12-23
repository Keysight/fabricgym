"""fabricgym.telemetry public namespace."""

import pytest

pytestmark = pytest.mark.unit


def test_types_importable():
    from fabricgym.telemetry import (  # noqa: F401
        CollectorSettings,
        TelemetryConfig,
        TelemetryError,
    )


def test_otel_names_importable():
    from fabricgym.telemetry import (  # noqa: F401
        OtelDatapoint,
        OtelRun,
        attribute_columns,
        otel_sql_session,
        read_otel_table,
    )
