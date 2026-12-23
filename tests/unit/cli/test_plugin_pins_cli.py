"""A changed plugin namespace stops every command (exit 4), and run_trials checks it too."""

import json

import pytest
from typer.testing import CliRunner

from fabricgym._cli.main import app
from fabricgym._config.installation.api import current
from fabricgym._infrastructure.plugin_pins import PIN_FILE, PluginNamespaceChanged
from fabricgym._utils import plugin_namespaces

pytestmark = pytest.mark.unit
runner = CliRunner()


@pytest.fixture
def changed_namespace(monkeypatch):
    monkeypatch.setattr(plugin_namespaces, "_declarations", lambda: [("fabricgym-otg", "otg.v2")])
    plugin_namespaces.reset_namespace_table()
    (current().bootstrap_dir / PIN_FILE).write_text(
        json.dumps({"version": 1, "packages": {"fabricgym-otg": "otg"}})
    )
    yield
    plugin_namespaces.reset_namespace_table()


def test_a_changed_namespace_stops_every_command_with_exit_4(changed_namespace):
    result = runner.invoke(app, ["results", "list"])
    assert result.exit_code == 4
    assert "fabricgym plugins accept fabricgym-otg" in result.stderr
    assert "now declares namespace 'otg.v2'" in result.stderr


def test_a_corrupt_record_stops_with_exit_4(monkeypatch):
    monkeypatch.setattr(plugin_namespaces, "_declarations", lambda: [("fabricgym-otg", "otg")])
    plugin_namespaces.reset_namespace_table()
    path = current().bootstrap_dir / PIN_FILE
    path.write_text("{oops")
    try:
        result = runner.invoke(app, ["results", "list"])
    finally:
        plugin_namespaces.reset_namespace_table()
    assert result.exit_code == 4
    assert str(path) in result.stderr


def test_version_still_works_with_a_changed_namespace(changed_namespace):
    assert runner.invoke(app, ["version"]).exit_code == 0


def test_trials_run_checks_pins(changed_namespace):
    from fabricgym._application.trials import run_trials

    with pytest.raises(PluginNamespaceChanged):
        run_trials(lambda ctx: {}, topology=None)  # type: ignore[arg-type]
