"""A settings file the settings model refuses is a one-line error, not a traceback.

Every unit test runs in its own temporary installation, so each test here writes
its workspace's settings files and runs the real top-level app."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from fabricgym._cli.main import app
from fabricgym._config.installation.api import current

pytestmark = pytest.mark.unit
runner = CliRunner()

# Commands that load the settings before doing anything else.
SETTINGS_COMMANDS = [["config", "show"], ["config", "upgrade"], ["telemetry", "start"]]


def _write(name: str, text: str) -> Path:
    path = current().workspace / "config" / name
    path.write_text(text)
    return path


def _one_line_error(result) -> str:
    assert result.exit_code != 0
    assert isinstance(result.exception, SystemExit), result.exception  # no uncaught error
    assert "Traceback" not in result.output
    lines: list[str] = result.stderr.strip().splitlines()
    assert len(lines) == 1, result.stderr
    return lines[0]


@pytest.mark.parametrize("command", SETTINGS_COMMANDS, ids=" ".join)
def test_an_unknown_key_names_the_file_the_key_and_the_fix(command):
    local = _write("fabricgym.local.yaml", "old_feature:\n  api_url: https://x.example.com\n")
    line = _one_line_error(runner.invoke(app, command))
    assert str(local) in line
    assert "'old_feature'" in line
    assert "remove" in line


def test_every_unknown_key_is_named():
    _write("fabricgym.local.yaml", "old_one: 1\nold_two: 2\n")
    line = _one_line_error(runner.invoke(app, ["config", "show"]))
    assert "'old_one'" in line and "'old_two'" in line


def test_an_unknown_nested_key_keeps_its_location():
    local = _write("fabricgym.local.yaml", "telemetry:\n  otel:\n    no_such_option: 1\n")
    line = _one_line_error(runner.invoke(app, ["config", "show"]))
    assert str(local) in line
    assert "telemetry.otel.no_such_option" in line


def test_an_invalid_value_keeps_pydantic_location_and_reason():
    local = _write("fabricgym.local.yaml", "telemetry:\n  prometheus_url: not-a-url\n")
    line = _one_line_error(runner.invoke(app, ["telemetry", "start"]))
    assert str(local) in line
    assert "telemetry.prometheus_url" in line
    assert "http" in line  # pydantic's reason, from the field's validator


def test_a_key_from_the_defaults_file_names_that_file():
    defaults = current().workspace / "config" / "fabricgym.yaml"
    defaults.write_text(defaults.read_text() + "\nleftover_section: {}\n")
    line = _one_line_error(runner.invoke(app, ["config", "show"]))
    assert str(defaults) in line
    assert "'leftover_section'" in line
    assert "fabricgym.local.yaml" not in line


def test_a_file_that_is_not_yaml_names_the_file():
    local = _write("fabricgym.local.yaml", "telemetry: [unclosed\n")
    line = _one_line_error(runner.invoke(app, ["config", "show"]))
    assert str(local) in line and "not valid YAML" in line


def test_a_file_that_is_not_a_mapping_names_the_file():
    local = _write("fabricgym.local.yaml", "- a\n- b\n")
    line = _one_line_error(runner.invoke(app, ["config", "show"]))
    assert str(local) in line and "mapping" in line


def test_a_bad_value_from_the_environment_names_the_environment(monkeypatch):
    _write("fabricgym.local.yaml", "telemetry:\n  scrape_interval_sec: 1\n")
    # The defaults file has a telemetry section but no fabricgym_exporter_port.
    monkeypatch.setenv("FABRICGYM_TELEMETRY__FABRICGYM_EXPORTER_PORT", "80")
    line = _one_line_error(runner.invoke(app, ["config", "show"]))
    assert "telemetry.fabricgym_exporter_port" in line
    assert "FABRICGYM_" in line and "fabricgym.local.yaml" not in line
