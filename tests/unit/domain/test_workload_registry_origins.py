"""The workload registry remembers which distribution each workload came from."""

from types import SimpleNamespace

import pytest

from fabricgym._domain.workloads.registry import WorkloadDefinition, WorkloadRegistry
from fabricgym._utils import plugin_namespaces


@pytest.fixture(autouse=True)
def _acme_namespace(monkeypatch):
    plugin_namespaces.reset_namespace_table()
    monkeypatch.setattr(plugin_namespaces, "_declarations", lambda: [("acme-pairs", "acme")])
    yield
    plugin_namespaces.reset_namespace_table()


_EP_PATH = "fabricgym._domain.workloads.registry.importlib.metadata.entry_points"


class _NoRunner:
    def run(self, workload, topology):
        raise NotImplementedError


def _acme_definition() -> WorkloadDefinition:
    return WorkloadDefinition(
        vendor="acme",
        name="pairs",
        description="acme pairs",
        provides=[],
        params=[],
        runner_factory=lambda ctx: _NoRunner(),
    )


class _EntryPoint:
    def __init__(self, defn, dist):
        self.name = "acme_pairs"
        self._defn = defn
        self.dist = dist

    def load(self):
        return self._defn


def _patch_eps(monkeypatch, dist):
    ep = _EntryPoint(_acme_definition(), dist)
    monkeypatch.setattr(_EP_PATH, lambda group=None: [ep])


def test_discovered_workload_records_its_distribution(monkeypatch):
    _patch_eps(monkeypatch, SimpleNamespace(name="acme-pairs"))
    reg = WorkloadRegistry()
    reg.discover_plugins()
    assert reg.distribution_of("acme.pairs") == "acme-pairs"


def test_entry_point_without_dist_records_none(monkeypatch):
    _patch_eps(monkeypatch, None)
    reg = WorkloadRegistry()
    reg.discover_plugins()
    assert reg.get("acme.pairs") is not None
    assert reg.distribution_of("acme.pairs") is None


def test_registered_by_hand_or_unknown_has_no_distribution():
    reg = WorkloadRegistry()
    reg.register(_acme_definition())
    assert reg.distribution_of("acme.pairs") is None
    assert reg.distribution_of("nope.nope") is None


def test_clear_forgets_distributions(monkeypatch):
    _patch_eps(monkeypatch, SimpleNamespace(name="acme-pairs"))
    reg = WorkloadRegistry()
    reg.discover_plugins()
    reg.clear()
    assert reg.distribution_of("acme.pairs") is None


def test_registered_by_hand_then_discovered_learns_its_distribution(monkeypatch):
    defn = _acme_definition()
    reg = WorkloadRegistry()
    reg.register(defn)
    monkeypatch.setattr(
        _EP_PATH, lambda group=None: [_EntryPoint(defn, SimpleNamespace(name="acme-pairs"))]
    )
    reg.discover_plugins()
    assert reg.get("acme.pairs") is defn
    assert reg.distribution_of("acme.pairs") == "acme-pairs"
    assert reg.load_failures == {}
