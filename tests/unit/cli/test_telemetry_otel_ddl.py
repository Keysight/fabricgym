import pytest
from typer.testing import CliRunner

from fabricgym._cli.telemetry import telemetry_app

pytestmark = pytest.mark.unit


def test_ddl_prints_schema_for_database():
    result = CliRunner().invoke(telemetry_app, ["otel", "ddl", "--database", "kt_otel"])
    assert result.exit_code == 0, result.output
    assert "CREATE TABLE IF NOT EXISTS kt_otel.otel_metrics_gauge" in result.output
    assert "`TimeUnix` DateTime64(9)" in result.output


def test_ddl_rejects_bad_database():
    result = CliRunner().invoke(telemetry_app, ["otel", "ddl", "--database", "x; DROP"])
    assert result.exit_code == 2
    assert "invalid ClickHouse database name" in result.output
