"""Each lab type's card agrees with what ``lab status`` asks of a lab of that type.

The design's anti-goal as a test: a card that promises less than ``lab status``
later asks for, or more than it ever will, fails here. The rows come from
``resolve_choices`` on an empty lab, so a new lab type is covered without
editing this file. Every row is also run with the traffic-generator chassis
supplied by a plugin outside core, so the agreement does not depend on core
shipping it.

This lives beside the CLI tests, not under ``tests/unit/application``, because
``make_lab`` is a fixture of ``tests/unit/cli``.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from fabricgym._application import lab_choices
from fabricgym._application.fabric_defaults import EMULATOR_NOS
from fabricgym._application.lab_choices import resolve_choices
from fabricgym._application.lab_status import first_test, lab_status
from fabricgym._application.lab_status.needs import RULE_PHRASES
from fabricgym._cli._installation_description import described_kinds
from fabricgym._cli.fabric import _bound_status, _paths
from fabricgym._cli.lab import _results_root
from fabricgym._cli.main import app
from fabricgym._infrastructure.fabric import nos_registry
from fabricgym._infrastructure.fabric.nos_registry import NosDefinition, NosRegistry
from fabricgym._utils.plugin_namespaces import ProblemSink

pytestmark = pytest.mark.unit
runner = CliRunner()
MakeLab = Callable[[str], Path]


CHASSIS_TOKEN = "keysight-aresone"

PLUGIN_CHASSIS = NosDefinition(
    vendor="acme",
    name="chassis-os",
    kind="acme-chassis",
    nos_names=frozenset({CHASSIS_TOKEN}),
)
"""A traffic-generator chassis NOS as a package outside core would publish it."""


class _PluginChassisRegistry(NosRegistry):
    """The installed NOS plugins, with the chassis NOS from a package outside core.

    Whatever definition already answers to the chassis NOS name is dropped, so
    only the plugin's serves it. ``built_by`` records the module that built
    each one, proving which commands reached this class.
    """

    built_by: list[str] = []

    def discover_plugins(self, problems: ProblemSink | None = None) -> None:
        super().discover_plugins(problems)
        type(self).built_by.append(sys._getframe(1).f_globals["__name__"])
        for defn in [d for d in self.definitions() if CHASSIS_TOKEN in d.nos_tokens]:
            self._unregister(defn)
        self.register(PLUGIN_CHASSIS, package="acme-chassis-plugin")


_INIT = "fabricgym._cli.lab"  # `lab init`'s offered lab types
_STATUS = first_test.__name__  # `lab status`'s NOS registry


def _use_registry(monkeypatch: pytest.MonkeyPatch, registry_class: type[NosRegistry]) -> None:
    """Make ``lab choices``, ``lab init`` and ``lab status`` build ``registry_class``."""
    monkeypatch.setattr(lab_choices, "NosRegistry", registry_class)
    monkeypatch.setattr(first_test, "NosRegistry", registry_class)
    monkeypatch.setattr(nos_registry, "NosRegistry", registry_class)  # `lab init` imports it late


def _status(root: Path):  # type: ignore[no-untyped-def]
    return lab_status(
        root,
        results_root=_results_root(),
        kinds=described_kinds(),
        bound_status=lambda path: _bound_status(path, root, _paths()),
    )


def _tree(root: Path) -> set[Path]:
    return {p for p in root.rglob("*") if p.is_file()}


def _disagreements(row: dict[str, Any], root: Path, plugin: bool) -> list[str]:
    """What differs between ``row``'s card and ``lab status`` of a lab made from it.

    With ``plugin``, also that ``lab init`` and ``lab status`` each built the
    plugin chassis registry.
    """
    before = _tree(root)
    try:
        _PluginChassisRegistry.built_by.clear()
        r = runner.invoke(app, ["lab", "init", "--type", row["value"], "--lab-dir", str(root)])
        if r.exit_code != 0:
            return [f"lab init exited {r.exit_code}: {r.output}"]
        problems = []
        if plugin and _INIT not in _PluginChassisRegistry.built_by:
            problems.append("lab init did not build the plugin chassis registry")
        written = {p.parent.name for p in _tree(root) - before}
        expected = {"specs", *(["sites"] if "site" in row["creates"] else [])}
        if written != expected:
            problems.append(f"card creates {sorted(expected)}, lab init wrote {sorted(written)}")
        _PluginChassisRegistry.built_by.clear()
        (p,) = _status(root).pipelines
        if plugin and _STATUS not in _PluginChassisRegistry.built_by:
            problems.append("lab status did not build the plugin chassis registry")
        if p.lab_type != row["value"]:
            problems.append(f"status reads the lab type back as {p.lab_type}")
        open_needs = [n for n in p.needs if n.state != "present"]
        if bool(open_needs) != bool(row["fill_in"]):
            problems.append(
                f"card fill_in {row['fill_in']} but status needs {[n.path for n in open_needs]}"
            )
        discover = next(s for s in p.steps if s.id == "discover")
        says_discover = RULE_PHRASES["discover"] in row["fill_in"]
        if (discover.state != "not-needed") != says_discover:
            problems.append(
                f"discover step is {discover.state}, card says discover: {says_discover}"
            )
        if {f.workload for f in p.first_test} != {t["workload"] for t in row["first_tests"]}:
            problems.append(
                f"card first tests {[t['workload'] for t in row['first_tests']]}, "
                f"status offers {[f.workload for f in p.first_test]}"
            )
        return problems
    finally:
        for path in _tree(root) - before:  # leave the lab empty for the next row
            path.unlink()


@pytest.fixture(params=["installed", "chassis-from-a-plugin"])
def registry_source(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    if request.param == "chassis-from-a-plugin":
        _use_registry(monkeypatch, _PluginChassisRegistry)
    return str(request.param)


def test_each_type_card_matches_what_lab_status_asks(make_lab: MakeLab, registry_source: str):
    root = make_lab("empty")
    _PluginChassisRegistry.built_by.clear()
    rows = resolve_choices(root)["sources"]["shapes"]
    assert rows, "an empty lab is offered no lab types"
    plugin = registry_source == "chassis-from-a-plugin"
    if plugin:
        assert _PluginChassisRegistry.built_by == [lab_choices.__name__]
        assert any(r["value"].endswith(f"+{CHASSIS_TOKEN}") for r in rows)
    failures = {
        row["value"]: problems for row in rows if (problems := _disagreements(row, root, plugin))
    }
    assert not failures


def test_the_plugin_chassis_gives_chassis_types(make_lab: MakeLab, monkeypatch: pytest.MonkeyPatch):
    """The plugin variant above must really exercise a chassis type from outside core."""
    root = make_lab("empty")
    _use_registry(monkeypatch, _PluginChassisRegistry)
    registry = _PluginChassisRegistry()
    registry.discover_plugins()
    serving = [d for d in registry.definitions() if CHASSIS_TOKEN in d.nos_tokens]
    assert serving == [PLUGIN_CHASSIS]
    assert PLUGIN_CHASSIS.nos_tokens & EMULATOR_NOS
    chassis_rows = [
        r
        for r in resolve_choices(root)["sources"]["shapes"]
        if r["value"].endswith(f"+{CHASSIS_TOKEN}")
    ]
    assert chassis_rows
