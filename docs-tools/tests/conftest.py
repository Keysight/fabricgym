"""Shared fixtures for the site generator's tests."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

FIXTURES = Path(__file__).parent / "fixtures"
BROKEN = Path(__file__).parent / "fixtures_broken"


@pytest.fixture
def module_dir(tmp_path, monkeypatch):
    """A directory on sys.path to write throwaway modules into."""
    monkeypatch.syspath_prepend(str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def _forget_throwaway_modules():
    before = set(sys.modules)
    yield
    for name in set(sys.modules) - before:
        if name.startswith(("throwaway", "fixture_plugin")):
            del sys.modules[name]


@pytest.fixture
def fixture_plugin(monkeypatch):
    import importlib

    monkeypatch.syspath_prepend(str(FIXTURES))
    importlib.invalidate_caches()
    return "fixture-plugin"


@pytest.fixture
def fixture_broken(fixture_plugin, monkeypatch):
    """Also install fixture-broken, whose entry point fails to load."""
    import importlib

    monkeypatch.syspath_prepend(str(BROKEN))
    importlib.invalidate_caches()
    return "fixture-broken"
