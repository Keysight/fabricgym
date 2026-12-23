"""A run's plugin provenance, and the plugin namespaces installed now, through ``fabricgym.runs``."""

from types import SimpleNamespace

import pytest

from fabricgym.runs import (
    PluginPackage,
    PluginProvenance,
    installed_namespaces,
    installed_plugin_packages,
    namespace_installed,
    plugin_provenance,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# plugin_provenance: read from a manifest
# ---------------------------------------------------------------------------


def test_provenance_reads_packages_and_owners():
    m = {
        "environment": {"plugins": [{"name": "acme-a", "version": "1.0.0", "editable": False}]},
        "plugin_owners": {"acme.a": "acme-a", "vendor.x": None},
    }
    p = plugin_provenance(m)
    assert isinstance(p, PluginProvenance)
    assert p.packages == (PluginPackage(name="acme-a", version="1.0.0", editable=False),)
    assert p.owners == {"acme.a": "acme-a", "vendor.x": None}


def test_provenance_absent_on_older_manifest():
    assert plugin_provenance({"environment": {}}) is None
    assert plugin_provenance({"environment": {"plugins": []}}) is None
    assert plugin_provenance(None) is None


def test_recorded_empty_owners_differ_from_not_recorded():
    p = plugin_provenance({"environment": {"plugins": []}, "plugin_owners": {}})
    assert p == PluginProvenance(packages=(), owners={})


def test_owners_without_package_list_is_not_an_error():
    assert plugin_provenance({"plugin_owners": {}}).packages == ()
    p = plugin_provenance({"environment": {}, "plugin_owners": {"acme.a": "acme-a"}})
    assert p.packages == ()
    assert p.owners == {"acme.a": "acme-a"}


def test_provenance_is_frozen():
    p = plugin_provenance({"plugin_owners": {"acme.a": None}})
    with pytest.raises(AttributeError):
        p.packages = ()  # type: ignore[misc]


# ---------------------------------------------------------------------------
# installed_plugin_packages: the public tuple form
# ---------------------------------------------------------------------------


def test_installed_plugin_packages_is_a_tuple_of_the_infra_list(monkeypatch):
    from fabricgym._infrastructure import plugin_packages

    listed = [PluginPackage(name="acme-a", version="1.0.0", editable=True)]
    monkeypatch.setattr(plugin_packages, "installed_plugin_packages", lambda: listed)
    assert installed_plugin_packages() == tuple(listed)


# ---------------------------------------------------------------------------
# installed_namespaces: discovered into fresh registries
# ---------------------------------------------------------------------------


class _EntryPoint:
    def __init__(self, name, value, dist=None):
        self.name = name
        self._value = value
        # One fake spans several namespaces, which no real package may; no dist is trusted.
        self.dist = dist

    def load(self):
        return self._value


class _NoRunner:
    def run(self, workload, topology):
        raise NotImplementedError


def _workload():
    from fabricgym._domain.workloads.registry import WorkloadDefinition

    return WorkloadDefinition(
        vendor="acme",
        name="pairs",
        description="acme pairs",
        provides=[],
        params=[],
        runner_factory=lambda ctx: _NoRunner(),
    )


def _source(name):
    from fabricgym._reporting.sources import SourceSpec

    return SourceSpec(name=name, builder=lambda loader: None)


def _role(name):
    from fabricgym._reporting.roles import RoleSpec
    from fabricgym._reporting.schema import TableSchema

    return RoleSpec(name=name, version="1.0.0", schema=TableSchema(columns=[]))


def _report(id_):
    from fabricgym._reporting.report import Report

    return Report(id=id_, title=id_, sections=[])


def _panel(id_):
    from fabricgym.reporting import LineSpec, Panel, Requires

    return Panel(
        id=id_,
        title=id_,
        tab="T",
        sql="SELECT run_id FROM run.runs WHERE has({run_ids:Array(String)}, run_id)",
        chart=LineSpec(title=id_, x="t", y="value", source_key="panel"),
        requires=Requires(tables=("run.runs",)),
        time_column=None,
    )


@pytest.fixture
def stub_plugins(monkeypatch):
    """Every discovery seam sees only these invented plugins."""
    from fabricgym._reporting import discovery
    from fabricgym._reporting import panels as panels_mod

    groups = {
        discovery.REPORTS_GROUP: [_EntryPoint("r", _report("acme.r.summary"))],
        discovery.ROLES_GROUP: [_EntryPoint("ro", [_role("vendor.z.counters")])],
        discovery.SOURCES_GROUP: [_EntryPoint("s", [_source("acme.x.qp"), _source("flat")])],
        panels_mod.PANELS_GROUP: [_EntryPoint("p", _panel("vendor.y.chart"))],
        "fabricgym.workloads": [_EntryPoint("w", _workload(), SimpleNamespace(name="acme-pairs"))],
    }

    def eps(*, group=None):
        return list(groups.get(group, []))

    monkeypatch.setattr(discovery, "entry_points", eps)
    monkeypatch.setattr(panels_mod, "entry_points", eps)
    monkeypatch.setattr("fabricgym._domain.workloads.registry.importlib.metadata.entry_points", eps)


@pytest.mark.usefixtures("stub_plugins")
def test_installed_namespaces_are_declared_namespaces_core_and_core_workloads(monkeypatch):
    """Plugin workloads and reporting names add nothing; only declarations do."""
    from fabricgym._utils import plugin_namespaces

    monkeypatch.setattr(plugin_namespaces, "_declarations", lambda: [("acme-pairs", "acme")])
    plugin_namespaces.reset_namespace_table()
    try:
        assert installed_namespaces() == frozenset({"acme", "fabricgym", "fabricgym.callback"})
    finally:
        plugin_namespaces.reset_namespace_table()


def test_installed_namespaces_loads_no_plugin(monkeypatch):
    import importlib.metadata as md

    original = md.EntryPoint.load

    def guarded(self):
        dist = getattr(self, "dist", None)
        if dist is not None and dist.name != "fabricgym":
            raise AssertionError(f"loaded non-core entry point {self.name} of {dist.name}")
        return original(self)

    monkeypatch.setattr(md.EntryPoint, "load", guarded)
    assert "fabricgym" in installed_namespaces()


def test_namespace_installed_respects_the_dot_boundary():
    installed = frozenset({"otg"})
    assert namespace_installed("otg.ccl", installed)
    assert namespace_installed("otg", installed)
    assert not namespace_installed("otgx", installed)
    assert not namespace_installed("otgx.ccl", installed)


def test_installed_namespaces_include_the_callback_workload():
    """The callback workload has no entry point, yet every trials.run manifest owns it."""
    assert "fabricgym.callback" in installed_namespaces()


@pytest.mark.usefixtures("stub_plugins")
def test_installed_namespaces_leaves_process_registries_alone():
    from fabricgym._domain.workloads.registry import default_registry
    from fabricgym._reporting.panels import default_panel_registry
    from fabricgym._reporting.report import default_report_registry
    from fabricgym._reporting.roles import default_role_registry
    from fabricgym._reporting.tables import default_source_registry

    defaults = (
        default_report_registry,
        default_role_registry,
        default_source_registry,
        default_panel_registry,
    )
    before = [r.names() for r in defaults]
    workloads_before = [d.qualified_name for d in default_registry.all()]

    installed_namespaces()

    assert [r.names() for r in defaults] == before
    assert [d.qualified_name for d in default_registry.all()] == workloads_before
    assert default_registry.distribution_of("acme.pairs") is None
