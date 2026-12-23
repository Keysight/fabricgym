"""Telemetry commands default to the workspace's telemetry project."""

from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from fabricgym._cli import _teardown_helpers
from fabricgym._cli.telemetry import telemetry_app
from fabricgym._config.installation.api import current

pytestmark = pytest.mark.unit

runner = CliRunner()


def test_status_defaults_to_workspace_telemetry() -> None:
    with patch("fabricgym._infrastructure.telemetry.DockerComposeManager") as manager:
        manager.return_value.ps.return_value = []
        result = runner.invoke(telemetry_app, ["status"])
    assert result.exit_code == 0, result.output
    manager.assert_called_once_with(current().workspace / "telemetry")


def test_stop_defaults_to_workspace_telemetry() -> None:
    """Stop also removes the managed gNMI collector, faked so no real docker runs."""
    with (
        patch("fabricgym._infrastructure.telemetry.DockerComposeManager") as manager,
        patch(
            "fabricgym._infrastructure.telemetry.managed_collector.ManagedCollector"
        ) as collector,
        patch(
            "fabricgym._infrastructure.telemetry.netdev_source.stop_netdev", return_value=[]
        ) as netdev,
    ):
        collector.return_value.stop.return_value = []
        result = runner.invoke(telemetry_app, ["stop"])
    assert result.exit_code == 0, result.output
    expected = current().workspace / "telemetry"
    manager.assert_called_once_with(expected)
    collector.assert_called_once_with(expected)
    netdev.assert_called_once_with(expected)


def test_project_dir_option_overrides_the_default(tmp_path) -> None:
    with patch("fabricgym._infrastructure.telemetry.DockerComposeManager") as manager:
        manager.return_value.ps.return_value = []
        runner.invoke(telemetry_app, ["status", "-d", str(tmp_path)])
    manager.assert_called_once_with(tmp_path)


def test_help_shows_no_resolved_path() -> None:
    result = runner.invoke(telemetry_app, ["start", "--help"])
    assert result.exit_code == 0
    assert str(current().workspace) not in result.output


def test_exporter_build_dir_is_in_workspace() -> None:
    from fabricgym._infrastructure.telemetry import gnmic

    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return MagicMock(returncode=1 if cmd[1] == "image" else 0)

    with patch.object(gnmic.subprocess, "run", fake_run):
        gnmic._build_gnmi_exporter_image()
    build = next(c for c in calls if c[1] == "build")
    assert build[-1] == str(current().workspace / "telemetry" / "gnmi-exporter")


def test_teardown_helpers_use_workspace_telemetry() -> None:
    with patch("fabricgym._infrastructure.telemetry.DockerComposeManager") as manager:
        _teardown_helpers.detect_telemetry()
        _teardown_helpers.cleanup_telemetry()
    expected = current().workspace / "telemetry"
    assert [c.args for c in manager.call_args_list] == [(expected,), (expected,)]


def test_stack_manager_defaults_to_workspace_telemetry() -> None:
    from fabricgym._infrastructure.telemetry import TelemetryStackManager

    assert TelemetryStackManager().project_dir == current().workspace / "telemetry"
