"""`fabricgym --version` and `fabricgym version` name core, then each installed plugin."""

from __future__ import annotations

import importlib.metadata
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from fabricgym._cli.main import app
from fabricgym._version import __version__

pytestmark = pytest.mark.unit
runner = CliRunner()


def _ep(group: str, dist: str | None, version: str = "1.2.3") -> SimpleNamespace:
    return SimpleNamespace(
        group=group, dist=None if dist is None else SimpleNamespace(name=dist, version=version)
    )


@pytest.fixture
def installed(monkeypatch: pytest.MonkeyPatch):
    def set_eps(*eps: SimpleNamespace) -> None:
        monkeypatch.setattr(importlib.metadata, "entry_points", lambda: list(eps))

    return set_eps


@pytest.mark.parametrize("args", [["--version"], ["version"]])
def test_version_lists_each_plugin_once_after_core(installed, args):
    installed(
        _ep("fabricgym.workloads", "fabricgym"),  # core's own registrations are not a plugin
        _ep("fabricgym.workloads", "fabricgym-trafficgen", "2.0.0"),
        _ep("fabricgym.sources", "fabricgym-trafficgen", "2.0.0"),
        _ep("fabricgym.namespace", "Fabricgym_Acme", "0.4.1"),
        _ep("console_scripts", "unrelated-tool"),
        _ep("fabricgym.docs", None),
    )
    result = runner.invoke(app, args, env={"NO_COLOR": "1", "COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        f"FabricGym v{__version__}",
        "  fabricgym-acme 0.4.1",
        "  fabricgym-trafficgen 2.0.0",
    ]


def test_version_without_plugins_is_one_line(installed):
    installed(_ep("fabricgym.workloads", "fabricgym"))
    result = runner.invoke(app, ["--version"], env={"NO_COLOR": "1"})
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [f"FabricGym v{__version__}"]
