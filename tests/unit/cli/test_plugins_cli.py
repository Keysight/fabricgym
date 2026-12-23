"""`fabricgym plugins list|accept|forget`, which must work while a pin mismatches."""

import json

import pytest
from typer.testing import CliRunner

from fabricgym._cli.main import app
from fabricgym._config.installation.api import current
from fabricgym._domain.schemas_v3 import PluginPackage
from fabricgym._infrastructure.plugin_pins import PIN_FILE
from fabricgym._utils import plugin_namespaces

pytestmark = pytest.mark.unit
runner = CliRunner()


def _pin_path():
    return current().bootstrap_dir / PIN_FILE


def _records():
    return json.loads(_pin_path().read_text())["packages"]


@pytest.fixture
def installed(monkeypatch):
    """fabricgym-otg declares 'otg'; fabricgym-plain declares nothing."""
    monkeypatch.setattr(plugin_namespaces, "_declarations", lambda: [("fabricgym-otg", "otg")])
    monkeypatch.setattr(
        "fabricgym._cli.plugins.installed_plugin_packages",
        lambda: [
            PluginPackage(name="fabricgym-otg", version="0.1.0", editable=False),
            PluginPackage(name="fabricgym-plain", version="2.0", editable=False),
        ],
    )
    plugin_namespaces.reset_namespace_table()
    yield
    plugin_namespaces.reset_namespace_table()


def test_list_shows_package_version_and_namespace(installed):
    result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code == 0, result.output
    otg = next(line for line in result.stdout.splitlines() if "fabricgym-otg" in line)
    assert "0.1.0" in otg and "otg" in otg.replace("fabricgym-otg", "")
    plain = next(line for line in result.stdout.splitlines() if "fabricgym-plain" in line)
    assert "2.0" in plain and "none" in plain


@pytest.fixture
def fake_entry_points(monkeypatch, installed):
    """Entry points for the reporting seam: a declared package registering an id
    outside its namespace, and an undeclared package registering one."""
    from types import SimpleNamespace

    from tests.unit.methodologies.helpers import make_methodology

    eps = [
        SimpleNamespace(
            name="stray",
            load=lambda: make_methodology(id="elsewhere.exp"),
            dist=SimpleNamespace(name="fabricgym-otg"),
        ),
        SimpleNamespace(
            name="plain",
            load=lambda: make_methodology(id="plain.exp"),
            dist=SimpleNamespace(name="fabricgym-plain"),
        ),
    ]
    monkeypatch.setattr(
        "fabricgym._reporting.discovery.entry_points",
        lambda group: eps if group == "fabricgym.methodologies" else [],
    )


def test_list_runs_discovery_and_shows_every_refusal_reason(fake_entry_points):
    result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code == 0, result.output
    assert "owns namespace 'otg', so it may not register 'elsewhere.exp'" in result.stdout
    assert "declares no namespace, so it may not register 'plain.exp'" in result.stdout


def test_list_says_an_undeclared_package_registers_nothing(installed):
    result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code == 0, result.output
    assert "declares no namespace, so everything it registers is refused" in result.stdout
    assert "fabricgym-plain" in result.stdout.split("Refused:")[1]


def test_list_does_not_write_the_pin_record(fake_entry_points):
    runner.invoke(app, ["plugins", "list"])
    assert not _pin_path().exists()


def test_list_survives_a_seam_whose_discovery_raises(installed, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("seam exploded")

    monkeypatch.setattr("fabricgym._reporting.panels.discover_panels", boom)
    result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code == 0, result.output
    assert "seam exploded" in result.stdout


def test_list_shows_a_declaration_refusal(monkeypatch):
    monkeypatch.setattr(plugin_namespaces, "_declarations", lambda: [("bad-pkg", "fabricgym.x")])
    monkeypatch.setattr("fabricgym._cli.plugins.installed_plugin_packages", lambda: [])
    plugin_namespaces.reset_namespace_table()
    try:
        result = runner.invoke(app, ["plugins", "list"])
    finally:
        plugin_namespaces.reset_namespace_table()
    assert result.exit_code == 0
    assert "bad-pkg" in result.stdout
    assert "reserved for FabricGym itself" in result.stdout


def test_accept_records_the_namespace(installed):
    result = runner.invoke(app, ["plugins", "accept", "Fabricgym_OTG"])
    assert result.exit_code == 0, result.output
    assert "fabricgym-otg" in result.stdout and "otg" in result.stdout
    assert _records() == {"fabricgym-otg": "otg"}


def test_accept_of_a_package_that_is_not_installed_exits_1(installed):
    result = runner.invoke(app, ["plugins", "accept", "nope"])
    assert result.exit_code == 1
    assert "not installed" in result.stderr
    assert not _pin_path().exists()


def test_accept_of_a_package_with_no_namespace_exits_1(installed):
    result = runner.invoke(app, ["plugins", "accept", "fabricgym-plain"])
    assert result.exit_code == 1
    assert "declares no namespace" in result.stderr
    assert not _pin_path().exists()


def test_forget_removes_the_record(installed):
    _pin_path().write_text(json.dumps({"version": 1, "packages": {"fabricgym-otg": "otg"}}))
    result = runner.invoke(app, ["plugins", "forget", "fabricgym-otg"])
    assert result.exit_code == 0
    assert "removed" in result.stdout.lower()
    assert _records() == {}


def test_forget_without_a_record_says_so(installed):
    result = runner.invoke(app, ["plugins", "forget", "fabricgym-otg"])
    assert result.exit_code == 0
    assert "no record" in result.stdout.lower()


@pytest.mark.parametrize("sub", ["accept", "forget"])
def test_a_corrupt_record_exits_4_and_is_kept(installed, sub):
    _pin_path().write_text("{oops")
    result = runner.invoke(app, ["plugins", sub, "fabricgym-otg"])
    assert result.exit_code == 4
    assert str(_pin_path()) in result.stderr
    assert _pin_path().read_text() == "{oops"


def test_plugins_commands_work_while_a_pin_mismatches(installed):
    _pin_path().write_text(json.dumps({"version": 1, "packages": {"fabricgym-otg": "old"}}))
    assert runner.invoke(app, ["results", "list"]).exit_code == 4
    assert runner.invoke(app, ["plugins", "list"]).exit_code == 0
    assert runner.invoke(app, ["plugins", "accept", "fabricgym-otg"]).exit_code == 0
    assert runner.invoke(app, ["results", "list"]).exit_code == 0
