"""A plugin package's namespace is pinned on first sight; a change needs an explicit accept."""

import json
from pathlib import Path

import pytest

from fabricgym._infrastructure import plugin_pins
from fabricgym._infrastructure.plugin_pins import (
    PIN_FILE,
    PinRecordError,
    PluginNamespaceChanged,
    accept,
    check_pins,
    forget,
    verify_plugin_namespaces,
)
from fabricgym._utils import plugin_namespaces

pytestmark = pytest.mark.unit

CHANGED = """\
error: fabricgym-otg now declares namespace 'otg.v2'; it declared 'otg'
when FabricGym first saw it. A plugin update that changes its namespace
changes what it may register. If you expect this change:
    fabricgym plugins accept fabricgym-otg
"""

HANDS = """\
error: b declares namespace 'otg', which FabricGym first saw declared by a.
A plugin update that changes its namespace changes what it may register.
If you expect this change:
    fabricgym plugins accept b
"""


def _record(path: Path, packages: dict[str, str]) -> None:
    path.write_text(json.dumps({"version": 1, "packages": packages}))


def _read(path: Path) -> dict[str, str]:
    packages: dict[str, str] = json.loads(path.read_text())["packages"]
    return packages


def test_first_sight_is_recorded_silently(tmp_path):
    path = tmp_path / PIN_FILE
    check_pins({"fabricgym-otg": "otg"}, path)
    assert json.loads(path.read_text()) == {"version": 1, "packages": {"fabricgym-otg": "otg"}}


def test_unchanged_passes_without_rewriting(tmp_path, monkeypatch):
    path = tmp_path / PIN_FILE
    _record(path, {"fabricgym-otg": "otg"})
    monkeypatch.setattr(plugin_pins.os, "replace", lambda *a: pytest.fail("rewrote the file"))
    check_pins({"fabricgym-otg": "otg"}, path)
    assert _read(path) == {"fabricgym-otg": "otg"}


def test_changed_namespace_fails_with_the_spec_text(tmp_path):
    path = tmp_path / PIN_FILE
    _record(path, {"fabricgym-otg": "otg"})
    with pytest.raises(PluginNamespaceChanged) as exc:
        check_pins({"fabricgym-otg": "otg.v2"}, path)
    assert str(exc.value) == CHANGED.rstrip("\n")
    assert _read(path) == {"fabricgym-otg": "otg"}


def test_namespace_changing_hands_fails(tmp_path):
    path = tmp_path / PIN_FILE
    _record(path, {"a": "otg"})
    with pytest.raises(PluginNamespaceChanged) as exc:
        check_pins({"b": "otg"}, path)
    assert str(exc.value) == HANDS.rstrip("\n")


def test_a_mismatch_writes_nothing_even_for_new_packages(tmp_path):
    path = tmp_path / PIN_FILE
    _record(path, {"a": "x"})
    before = path.read_text()
    with pytest.raises(PluginNamespaceChanged):
        check_pins({"a": "y", "new": "z"}, path)
    assert path.read_text() == before


def test_uninstalled_records_survive_and_catch_a_reinstall(tmp_path):
    path = tmp_path / PIN_FILE
    _record(path, {"a": "otg"})
    check_pins({"c": "other"}, path)  # a is gone: its record stays
    assert _read(path) == {"a": "otg", "c": "other"}
    with pytest.raises(PluginNamespaceChanged):
        check_pins({"b": "otg"}, path)  # another package takes the vacated namespace
    check_pins({"a": "otg", "c": "other"}, path)  # the original coming back is fine


def test_names_are_canonicalized(tmp_path):
    path = tmp_path / PIN_FILE
    check_pins({"Fabricgym_OTG": "otg"}, path)
    assert _read(path) == {"fabricgym-otg": "otg"}
    check_pins({"fabricgym-otg": "otg"}, path)


@pytest.mark.parametrize("content", ["{not json", json.dumps({"version": 1}), "[]"])
def test_corrupt_record_is_an_error_naming_the_file(tmp_path, content):
    path = tmp_path / PIN_FILE
    path.write_text(content)
    with pytest.raises(PinRecordError) as exc:
        check_pins({"a": "x"}, path)
    assert str(path) in str(exc.value)
    assert path.read_text() == content


def test_accept_and_forget(tmp_path):
    path = tmp_path / PIN_FILE
    _record(path, {"a": "otg", "keep": "k"})
    accept("b", {"b": "otg", "keep": "k"}, path)  # takes over: a's record goes
    assert _read(path) == {"b": "otg", "keep": "k"}
    accept("keep", {"keep": "k2"}, path)
    assert _read(path)["keep"] == "k2"
    with pytest.raises(ValueError, match="nope"):
        accept("nope", {"b": "otg"}, path)
    forget("b", path)
    assert _read(path) == {"keep": "k2"}
    forget("unknown", path)  # a no-op
    assert _read(path) == {"keep": "k2"}


def test_verify_uses_the_installation_and_the_table(monkeypatch):
    from fabricgym._config.installation.api import current

    monkeypatch.setattr(plugin_namespaces, "_declarations", lambda: [("fabricgym-otg", "otg")])
    plugin_namespaces.reset_namespace_table()
    try:
        verify_plugin_namespaces()
        assert _read(current().bootstrap_dir / PIN_FILE) == {"fabricgym-otg": "otg"}
    finally:
        plugin_namespaces.reset_namespace_table()


@pytest.mark.no_installation
def test_no_installation_skips_the_check(monkeypatch):
    monkeypatch.setattr(plugin_namespaces, "_declarations", lambda: [("fabricgym-otg", "otg")])
    plugin_namespaces.reset_namespace_table()
    try:
        verify_plugin_namespaces()
    finally:
        plugin_namespaces.reset_namespace_table()
