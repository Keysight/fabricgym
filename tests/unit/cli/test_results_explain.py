"""`fabricgym results explain <report-id>` over a report addressed by id."""

import pytest
from typer.testing import CliRunner

from fabricgym._cli.main import app
from tests.unit.reporting.fixtures_reports import fabric_report, registered

runner = CliRunner()


@pytest.fixture(autouse=True)
def _fabric_report():
    """The stand-in report, registered under `test.fabric` for each test."""
    with registered(fabric_report()):
        yield


def test_explain_prints_the_reports_structure():
    result = runner.invoke(app, ["results", "explain", "test.fabric"])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("test.fabric — Fabric Telemetry\n")
    assert "  section fabric_health: Fabric Health Diagnostics [per fabric]\n" in result.output
    assert "    requires (section, any run): fabric has at least 2 switch tiers\n" in result.output


def test_explain_without_an_id_lists_reports():
    result = runner.invoke(app, ["results", "explain"])
    assert result.exit_code == 0
    assert "fabricgym.workload_diagnostics" in result.output
    assert "test.fabric" in result.output


def test_explain_an_unknown_id_fails_naming_the_registered_ones():
    result = runner.invoke(app, ["results", "explain", "no.such.report"])
    assert result.exit_code == 1
    assert "fabricgym.workload_diagnostics" in result.output
    assert "test.fabric" in result.output
