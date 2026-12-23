"""Every registry's discovery refuses an id outside the namespace its package declares."""

from __future__ import annotations

import dataclasses
import logging
from types import SimpleNamespace

import pytest

from fabricgym._utils import plugin_namespaces
from fabricgym._utils.plugin_namespaces import (
    namespace_refusals,
    reset_namespace_table,
)

pytestmark = pytest.mark.unit

DIST = SimpleNamespace(name="acme-plugin")


@pytest.fixture(autouse=True)
def _declared(monkeypatch):
    reset_namespace_table()
    monkeypatch.setattr(plugin_namespaces, "_declarations", lambda: [("acme-plugin", "acme")])
    yield
    reset_namespace_table()


def _ep(name, value, dist=DIST):
    return SimpleNamespace(name=name, load=lambda: value, dist=dist)


def _assert_refused(caplog, name="otg.spoof"):
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert any("'acme-plugin' owns namespace 'acme'" in m and repr(name) in m for m in errors), (
        errors
    )
    reasons = namespace_refusals()["acme-plugin"]
    assert any(name in r for r in reasons), reasons


# Each case: (install eps, run discovery, names registered, make item by name)


def _reports(monkeypatch):
    from fabricgym._reporting import discovery
    from fabricgym._reporting.report import Report, ReportRegistry

    def run(eps):
        monkeypatch.setattr(
            discovery,
            "entry_points",
            lambda *, group: list(eps) if group == discovery.REPORTS_GROUP else [],
        )
        reg = ReportRegistry()
        discovery.discover(report_registry=reg)
        return reg.names()

    return run, lambda n: Report(id=n, title=n, sections=[])


def _roles(monkeypatch):
    from fabricgym._reporting import discovery
    from fabricgym._reporting.roles import RoleRegistry, RoleSpec
    from fabricgym._reporting.schema import TableSchema

    def run(eps):
        monkeypatch.setattr(
            discovery,
            "entry_points",
            lambda *, group: list(eps) if group == discovery.ROLES_GROUP else [],
        )
        reg = RoleRegistry()
        discovery.discover(role_registry=reg)
        return reg.names()

    return run, lambda n: RoleSpec(name=n, version="1.0.0", schema=TableSchema(columns=[]))


def _sources(monkeypatch):
    from fabricgym._reporting import discovery
    from fabricgym._reporting.sources import SourceRegistry, SourceSpec

    def run(eps):
        monkeypatch.setattr(
            discovery,
            "entry_points",
            lambda *, group: list(eps) if group == discovery.SOURCES_GROUP else [],
        )
        reg = SourceRegistry()
        discovery.discover(source_registry=reg)
        return reg.names()

    return run, lambda n: SourceSpec(name=n, builder=lambda loader: None)


def _panels(monkeypatch):
    from fabricgym._reporting import panels
    from tests.unit.reporting.test_panels import _gpu

    def run(eps):
        monkeypatch.setattr(panels, "entry_points", lambda group: list(eps))
        reg = panels.PanelRegistry()
        panels.discover_panels(reg)
        return [p.id for p in reg.all()]

    return run, lambda n: _gpu(id=n)


def _methodologies(monkeypatch):
    from fabricgym._methodologies import registry as reg_mod
    from tests.unit.methodologies.helpers import make_methodology

    def run(eps):
        monkeypatch.setattr(
            "fabricgym._reporting.discovery.entry_points",
            lambda group: list(eps) if group == reg_mod.METHODOLOGIES_GROUP else [],
        )
        reg = reg_mod.MethodologyRegistry()
        reg_mod.discover(reg)
        return reg.names()

    return run, lambda n: make_methodology(id=n)


def _workloads(monkeypatch):
    from fabricgym._domain.workloads.registry import WorkloadDefinition, WorkloadRegistry

    def run(eps):
        monkeypatch.setattr(
            "fabricgym._domain.workloads.registry.importlib.metadata.entry_points",
            lambda group=None: list(eps),
        )
        reg = WorkloadRegistry()
        reg.discover_plugins()
        return sorted(d.qualified_name for d in reg.all())

    def make(n):
        vendor, _, name = n.rpartition(".")
        return WorkloadDefinition(
            vendor=vendor,
            name=name,
            description="d",
            provides=[],
            params=[],
            runner_factory=lambda ctx: None,
        )

    return run, make


def _impairments(monkeypatch):
    from fabricgym._domain.impairments.registry import ImpairmentRegistry
    from tests.impairment_fakes import fake_definition

    def run(eps):
        monkeypatch.setattr(
            "fabricgym._domain.impairments.registry.importlib.metadata.entry_points",
            lambda group=None: list(eps),
        )
        reg = ImpairmentRegistry()
        reg.discover_plugins()
        return sorted(reg._defs)

    def make(n):
        vendor, _, name = n.rpartition(".")
        return dataclasses.replace(fake_definition(), vendor=vendor, name=name)

    return run, make


def _templates(monkeypatch):
    from fabricgym._domain.fabric.graph import ExpandedGraph
    from fabricgym._domain.fabric.templates.registry import TemplateDefinition, TemplateRegistry

    class Stub:
        def expand(self, **params):
            return ExpandedGraph(nodes=[], links=[])

    def run(eps):
        monkeypatch.setattr(
            "fabricgym._domain.fabric.templates.registry.importlib.metadata.entry_points",
            lambda group=None: list(eps),
        )
        reg = TemplateRegistry()
        reg.discover_plugins()
        return sorted(d.qualified_name for d in reg.all())

    def make(n):
        vendor, _, name = n.rpartition(".")
        return TemplateDefinition(
            vendor=vendor, name=name, description="d", params=[], template_factory=Stub
        )

    return run, make


# Registries keyed by a bare id (reports, roles, sources, panels, methodologies) take the
# id as given; those keyed ``vendor.name`` split it.
CASES = [_reports, _roles, _sources, _panels, _methodologies, _workloads, _impairments, _templates]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.__name__.strip("_"))
def test_in_namespace_registers_and_outside_is_refused(case, monkeypatch, caplog):
    run, make = case(monkeypatch)
    ok, spoof = make("acme.ok"), make("otg.spoof")
    with caplog.at_level(logging.ERROR):
        registered = run([_ep("ok", ok), _ep("spoof", spoof)])
    assert "acme.ok" in registered
    assert "otg.spoof" not in registered
    _assert_refused(caplog)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.__name__.strip("_"))
def test_registry_entries_with_no_dist_are_trusted(case, monkeypatch):
    run, make = case(monkeypatch)
    assert "otg.free" in run([_ep("free", make("otg.free"), dist=None)])
    assert namespace_refusals() == {}


def test_one_refused_item_does_not_stop_another_package(monkeypatch):
    run, make = _reports(monkeypatch)
    other = SimpleNamespace(name="other-plugin")
    monkeypatch.setattr(
        plugin_namespaces,
        "_declarations",
        lambda: [("acme-plugin", "acme"), ("other-plugin", "oth")],
    )
    reset_namespace_table()
    names = run([_ep("a", make("zzz.bad")), _ep("b", make("oth.good"), dist=other)])
    assert names == ["oth.good"]


def test_declaration_refusals_are_listed(monkeypatch):
    monkeypatch.setattr(plugin_namespaces, "_declarations", lambda: [("bad-plugin", "fabricgym.x")])
    reset_namespace_table()
    assert "bad-plugin" in namespace_refusals()


def test_repeated_discovery_records_a_refusal_once(monkeypatch):
    run, make = _reports(monkeypatch)
    eps = [_ep("spoof", make("otg.spoof"))]
    run(eps)
    run(eps)
    assert len(namespace_refusals()["acme-plugin"]) == 1
