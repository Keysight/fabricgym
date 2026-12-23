"""Listing installed plugin packages and mapping namespaces to their owners."""

import importlib.metadata
from types import SimpleNamespace

import pytest

from fabricgym._domain.workloads.registry import WorkloadDefinition, WorkloadRegistry
from fabricgym._infrastructure import plugin_packages
from fabricgym._infrastructure.plugin_packages import installed_plugin_packages, namespace_owners


@pytest.fixture(autouse=True)
def _fresh_namespace_table():
    from fabricgym._utils import plugin_namespaces

    plugin_namespaces.reset_namespace_table()
    yield
    plugin_namespaces.reset_namespace_table()


def _dist(name, *groups):
    eps = [SimpleNamespace(group=g, name=f"ep{i}") for i, g in enumerate(groups)]
    return SimpleNamespace(metadata={"Name": name}, entry_points=eps)


def _patch(monkeypatch, dists, versions=None, editable=lambda n: False):
    monkeypatch.setattr(plugin_packages.importlib.metadata, "distributions", lambda: dists)

    def fake_version(name):
        if versions is not None and name not in versions:
            raise importlib.metadata.PackageNotFoundError(name)
        return (versions or {}).get(name, "1.0")

    monkeypatch.setattr(plugin_packages.importlib.metadata, "version", fake_version)
    monkeypatch.setattr("fabricgym._config.installation.reconcile.editable", editable)


def test_lists_distributions_with_fabricgym_entry_points_sorted(monkeypatch):
    _patch(
        monkeypatch,
        [
            _dist("fabricgym", "fabricgym.workloads"),
            _dist("acme-b", "fabricgym.workloads"),
            _dist("acme-a", "fabricgym.sources"),
            _dist("unrelated", "console_scripts"),
        ],
        editable=lambda n: n == "acme-a",
    )
    pkgs = installed_plugin_packages()
    assert [p.name for p in pkgs] == ["acme-a", "acme-b"]
    assert [p.editable for p in pkgs] == [True, False]
    assert pkgs[0].version == "1.0"


def test_a_distribution_in_several_groups_is_listed_once(monkeypatch):
    _patch(monkeypatch, [_dist("acme-a", "fabricgym.workloads", "fabricgym.sources")])
    assert [p.name for p in installed_plugin_packages()] == ["acme-a"]


def test_the_same_distribution_found_twice_is_listed_once(monkeypatch):
    _patch(
        monkeypatch, [_dist("acme-a", "fabricgym.sources"), _dist("acme-a", "fabricgym.sources")]
    )
    assert [p.name for p in installed_plugin_packages()] == ["acme-a"]


def test_a_group_merely_containing_fabricgym_is_not_a_plugin(monkeypatch):
    _patch(monkeypatch, [_dist("acme-a", "other_fabricgym.files", "fabricgym")])
    assert installed_plugin_packages() == []


def test_uninstalled_between_listing_and_version_is_skipped(monkeypatch):
    _patch(
        monkeypatch,
        [_dist("acme-a", "fabricgym.workloads"), _dist("acme-b", "fabricgym.workloads")],
        versions={"acme-b": "2.0"},
    )
    pkgs = installed_plugin_packages()
    assert [(p.name, p.version) for p in pkgs] == [("acme-b", "2.0")]


def test_distribution_without_a_name_is_skipped(monkeypatch):
    nameless = SimpleNamespace(metadata={}, entry_points=[SimpleNamespace(group="fabricgym.x")])
    _patch(monkeypatch, [nameless])
    assert installed_plugin_packages() == []


class _Runner:
    def run(self, workload, topology):
        raise NotImplementedError


class _EntryPoint:
    name = "acme_pairs"
    dist = SimpleNamespace(name="acme-pairs")

    def load(self):
        return WorkloadDefinition(
            vendor="acme",
            name="pairs",
            description="acme pairs",
            provides=[],
            params=[],
            runner_factory=lambda ctx: _Runner(),
        )


def test_namespace_owners(monkeypatch, request):
    from fabricgym._utils import plugin_namespaces

    monkeypatch.setattr(plugin_namespaces, "_declarations", lambda: [("acme-pairs", "acme")])
    plugin_namespaces.reset_namespace_table()
    request.addfinalizer(plugin_namespaces.reset_namespace_table)
    monkeypatch.setattr(
        "fabricgym._domain.workloads.registry.importlib.metadata.entry_points",
        lambda group=None: [_EntryPoint()],
    )
    reg = WorkloadRegistry()
    reg.discover_plugins()
    assert namespace_owners(["fabricgym.callback", "acme.pairs", "vendor.x"], reg) == {
        "fabricgym.callback": "fabricgym",
        "acme.pairs": "acme-pairs",
        "vendor.x": None,
    }


def test_plugin_package_carries_its_declared_namespace(monkeypatch):
    _patch(
        monkeypatch,
        [
            SimpleNamespace(
                metadata={"Name": "Acme_Pairs"},
                entry_points=[
                    SimpleNamespace(group="fabricgym.workloads", name="w"),
                    SimpleNamespace(group="fabricgym.namespace", name="acme"),
                ],
            ),
            _dist("acme-b", "fabricgym.workloads"),
        ],
    )
    by_name = {p.name: p.namespace for p in installed_plugin_packages()}
    assert by_name == {"Acme_Pairs": "acme", "acme-b": None}


def test_namespace_owners_come_from_declarations_alone(monkeypatch):
    from fabricgym._utils import plugin_namespaces

    monkeypatch.setattr(
        plugin_namespaces,
        "_declarations",
        lambda: [("widget", "widget"), ("acme-pairs", "acme.pairs")],
    )
    empty = WorkloadRegistry()
    assert namespace_owners(
        ["widget", "widget.ccl", "widgetx", "acme.pairs.x", "acme.other", "fabricgym.callback"],
        empty,
    ) == {
        "widget": "widget",
        "widget.ccl": "widget",
        "widgetx": None,
        "acme.pairs.x": "acme-pairs",
        "acme.other": None,
        "fabricgym.callback": "fabricgym",
    }
