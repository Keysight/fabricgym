"""Entry-point discovery for roles, sources and reports.

``discover()`` is the loader the three registries were written against:
``roles.default_role_registry`` documents itself as "populated by installed
packages' entry points", ``reports/__init__.py`` says a report reaches the
registry "through discovery rather than through an import side effect", and
the plugin that ships the interim role pack already publishes
``fabricgym.roles`` / ``fabricgym.sources``. These tests pin that loader.

Nothing here imports an installed plugin, and nothing skips when one is
absent: the only entry points these assertions depend on are the ones
*core* publishes (``fabricgym.reports``), and every other group is
exercised against stub entry points this module builds. A clean CI install
runs all of it.
"""

import subprocess
import sys

import pytest

pytestmark = pytest.mark.unit


class _StubEntryPoint:
    """The two attributes ``discovery._load`` reads off an entry point.

    A stub rather than a real ``importlib.metadata.EntryPoint`` because
    the point is to hand ``_load`` an object *without* installing a
    distribution -- a real EntryPoint's ``load()`` imports its target, so
    faking one would mean shipping a module to import.
    """

    def __init__(self, name, value=None, error=None):
        self.name = name
        self._value = value
        self._error = error

    def load(self):
        if self._error is not None:
            raise self._error
        return self._value


def _stub_groups(monkeypatch, **groups):
    """Point ``discovery.entry_points`` at ``groups``, keyed by group name."""
    from fabricgym._reporting import discovery

    monkeypatch.setattr(
        discovery,
        "entry_points",
        lambda *, group: list(groups.get(group, [])),
    )


def _report(id_):
    from fabricgym._reporting.report import Report

    return Report(id=id_, title=id_, sections=[])


def _source(name):
    from fabricgym._reporting.sources import SourceSpec

    return SourceSpec(name=name, builder=lambda loader: None)


def _role(name):
    from fabricgym._reporting.roles import RoleSpec
    from fabricgym._reporting.schema import TableSchema

    return RoleSpec(name=name, version="1.0.0", schema=TableSchema(columns=[]))


# ---------------------------------------------------------------------------
# The property the whole task exists for: a report resolves by id
# ---------------------------------------------------------------------------


def test_a_report_resolves_by_id_without_importing_it():
    """The registry is empty until ``discover()`` fills it.

    Run in a cold subprocess and asserted in three steps, because "without
    importing it" is a claim about what is *absent*: importing
    ``report.py`` must not drag the report module in, the registry must
    therefore be empty, and ``discover()`` must be what changes that. In
    this session's interpreter any earlier test could have imported the
    module or called ``discover()``, which would make every step pass for
    the wrong reason.
    """
    code = (
        "import sys;"
        "from fabricgym._reporting.report import default_report_registry;"
        # No import side effect: nothing imported the report module...
        "assert 'fabricgym._reporting.reports.workload_diagnostics' not in sys.modules, "
        "'importing report.py pulled the report module in';"
        # ...so nothing can have registered it.
        "assert default_report_registry.names() == [], "
        "f'registry was pre-populated: {default_report_registry.names()}';"
        "from fabricgym._reporting.discovery import discover;"
        "discover();"
        "assert 'fabricgym.workload_diagnostics' in default_report_registry.names(), "
        "f'discovery did not register it: {default_report_registry.names()}'"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


def test_core_registers_no_collective_report(monkeypatch):
    """With no plugin installed, core publishes no collective report.

    The collective sweep belongs to the plugin that produces the collective
    (spec D1). What remains is workload diagnostics and the link-failure
    methodology's own report, which measures JCT and stalls, never a
    collective's bandwidth.
    """
    from importlib.metadata import entry_points

    from fabricgym._reporting import discovery
    from fabricgym._reporting.report import ReportRegistry

    # Only core's own distribution's entry points, so a plugin installed in
    # the developer's venv cannot add a report to the answer.
    monkeypatch.setattr(
        discovery,
        "entry_points",
        lambda *, group: [
            ep for ep in entry_points(group=group) if ep.dist and ep.dist.name == "fabricgym"
        ],
    )
    assert discovery.report_ids(report_registry=ReportRegistry()) == [
        "fabricgym.link_failure",
        "fabricgym.workload_diagnostics",
    ]


def test_discovery_registers_every_report_core_publishes():
    from fabricgym._reporting.discovery import discover
    from fabricgym._reporting.report import default_report_registry

    discover()

    names = default_report_registry.names()
    assert "fabricgym.link_failure" in names
    assert "fabricgym.workload_diagnostics" in names


# ---------------------------------------------------------------------------
# Idempotence
# ---------------------------------------------------------------------------


def test_discovery_is_idempotent():
    """A second ``discover()`` leaves the registry byte-for-byte as it was.

    Asserts object identity, not just the name list: a loader that
    re-registered and *replaced* the entry would keep the names equal while
    swapping what they point at. Identity is the narrowest statement of
    "the second call did nothing".

    What this does **not** prove is that the re-discovery fast path exists.
    Deleting it leaves this green, because ``_register`` catches the
    resulting ``DuplicateReportError`` and carries on -- the registry ends
    up identical either way, just noisier.
    ``test_a_second_discovery_of_one_entry_point_registers_once`` is the
    test that holds the fast path down, via the warning it must not emit.

    The non-emptiness assertion is load-bearing -- over an empty registry
    every claim below holds vacuously, and this test would then pass on a
    ``discover()`` that found nothing at all.
    """
    from fabricgym._reporting.discovery import discover
    from fabricgym._reporting.report import default_report_registry

    discover()
    first = {name: default_report_registry.get(name) for name in default_report_registry.names()}
    assert "fabricgym.workload_diagnostics" in first, (
        "nothing was discovered to be idempotent about"
    )

    discover()
    second = {name: default_report_registry.get(name) for name in default_report_registry.names()}

    assert list(second) == list(first)
    assert all(second[name] is first[name] for name in first)


def test_a_second_discovery_of_one_entry_point_registers_once(monkeypatch, caplog):
    """Idempotence over a group core does not publish, on a fresh registry.

    Also the one test that pins the re-discovery **fast path**, and it does
    so through the warning. Deleting ``_register``'s
    ``_registered(...) is spec`` check leaves the registry contents correct
    -- the duplicate is caught below it and discarded -- so contents alone
    cannot detect the deletion. What changes is the noise: every
    ``discover()`` in the process would then log a spurious collision per
    entry point, and ``check()`` calls it on every run.
    """
    import logging

    from fabricgym._reporting.discovery import discover
    from fabricgym._reporting.sources import SourceRegistry

    spec = _source("stub.only")
    _stub_groups(monkeypatch, **{"fabricgym.sources": [_StubEntryPoint("stub", spec)]})
    registry = SourceRegistry()

    discover(source_registry=registry)
    with caplog.at_level(logging.WARNING, logger="fabricgym._reporting.discovery"):
        discover(source_registry=registry)

    assert registry.names() == ["stub.only"]
    assert registry.get("stub.only") is spec
    # Re-discovery is silent: it recognised the same object, rather than
    # re-registering it and swallowing the collision.
    assert caplog.records == []


# ---------------------------------------------------------------------------
# What an entry point may hand back
# ---------------------------------------------------------------------------


def test_an_entry_point_may_hand_back_a_list(monkeypatch):
    """``fabricgym.roles``/``fabricgym.sources`` publish lists, not singletons.

    The installed plugin's two entry points resolve to ``ROLES`` and
    ``SOURCES``, both ``list[...]``, while a report entry point resolves to
    one ``Report``. Both shapes have to load.
    """
    from fabricgym._reporting.discovery import discover
    from fabricgym._reporting.sources import SourceRegistry

    _stub_groups(
        monkeypatch,
        **{
            "fabricgym.sources": [
                _StubEntryPoint("pack", [_source("pack.a"), _source("pack.b")]),
            ]
        },
    )
    registry = SourceRegistry()

    discover(source_registry=registry)

    assert registry.names() == ["pack.a", "pack.b"]


def test_roles_are_discovered_into_the_role_registry(monkeypatch):
    from fabricgym._reporting.discovery import discover
    from fabricgym._reporting.roles import RoleRegistry

    _stub_groups(
        monkeypatch,
        **{"fabricgym.roles": [_StubEntryPoint("pack", [_role("acme.tg.congestion_totals")])]},
    )
    registry = RoleRegistry()

    discover(role_registry=registry)

    assert registry.names() == ["acme.tg.congestion_totals"]


# ---------------------------------------------------------------------------
# A bad plugin degrades itself, never the run
# ---------------------------------------------------------------------------


def test_an_entry_point_that_raises_does_not_stop_the_others(monkeypatch):
    """One broken distribution must not cost every other one its sources.

    Mirrors ``WorkloadRegistry.discover_plugins``, which logs a failed
    plugin and carries on: discovery runs at report time, and a report that
    dies because some unrelated package's import is broken is exactly the
    blast radius the role layer exists to contain.
    """
    from fabricgym._reporting.discovery import discover
    from fabricgym._reporting.sources import SourceRegistry

    _stub_groups(
        monkeypatch,
        **{
            "fabricgym.sources": [
                _StubEntryPoint("broken", error=ImportError("no such module")),
                _StubEntryPoint("healthy", [_source("healthy.a")]),
            ]
        },
    )
    registry = SourceRegistry()

    discover(source_registry=registry)

    assert registry.names() == ["healthy.a"]


def test_an_entry_point_of_the_wrong_type_is_skipped(monkeypatch):
    """A ``fabricgym.sources`` entry point resolving to something else.

    Skipped rather than raised for the same reason as a failed load, and
    checked per element: a list whose *second* member is wrong must still
    register its first.
    """
    from fabricgym._reporting.discovery import discover
    from fabricgym._reporting.sources import SourceRegistry

    _stub_groups(
        monkeypatch,
        **{
            "fabricgym.sources": [
                _StubEntryPoint("mixed", [_source("mixed.a"), "not a SourceSpec"]),
            ]
        },
    )
    registry = SourceRegistry()

    discover(source_registry=registry)

    assert registry.names() == ["mixed.a"]


def test_two_distributions_claiming_one_name_leave_the_first_registered(monkeypatch):
    """A duplicate name is a packaging conflict, not a reason to refuse.

    ``SourceRegistry.register`` raises ``DuplicateSourceError``; discovery
    catches it, keeps the entry already registered and carries on, so a
    colliding third-party package cannot take the report down.
    """
    from fabricgym._reporting.discovery import discover
    from fabricgym._reporting.sources import SourceRegistry

    first, second = _source("contested.name"), _source("contested.name")
    _stub_groups(
        monkeypatch,
        **{
            "fabricgym.sources": [
                _StubEntryPoint("first", [first]),
                _StubEntryPoint("second", [second]),
                _StubEntryPoint("third", [_source("uncontested.name")]),
            ]
        },
    )
    registry = SourceRegistry()

    discover(source_registry=registry)

    assert registry.get("contested.name") is first
    assert registry.names() == ["contested.name", "uncontested.name"]


# ---------------------------------------------------------------------------
# The public subject
# ---------------------------------------------------------------------------


def test_public_subject_exports_the_report_vocabulary():
    from fabricgym import reporting

    for name in (
        "Report",
        "Section",
        "Chart",
        "column",
        "RoleSpec",
        "SourceSpec",
        "Criterion",
        "check",
        "generate",
    ):
        assert name in reporting.__all__
        assert getattr(reporting, name) is not None


# ---------------------------------------------------------------------------
# End to end: a discovered provider's data reaches the rendered report
# ---------------------------------------------------------------------------


@pytest.fixture
def _pristine_registries():
    """Snapshot and restore the three process-global default registries.

    A test that discovers stand-ins into the defaults would otherwise leave
    them there for every later test in the session. The registries expose no
    ``unregister``, so this restores their internal maps directly -- the
    approach ``conftest._standin_workload`` already uses for the workload
    registry.
    """
    from fabricgym._reporting.report import default_report_registry
    from fabricgym._reporting.roles import default_role_registry
    from fabricgym._reporting.tables import default_source_registry

    maps = (
        default_report_registry._reports,
        default_role_registry._specs,
        default_source_registry._specs,
    )
    saved = [dict(m) for m in maps]
    yield
    for live, original in zip(maps, saved, strict=True):
        live.clear()
        live.update(original)


def _latency_frame():
    """A per-QP latency table in the stand-in role's own column names."""
    import pandas as pd

    return pd.DataFrame(
        {
            "latency_min_ns": [100.0, 210.0, 220.0, 110.0],
            "latency_avg_ns": [150.0, 260.0, 270.0, 160.0],
            "latency_max_ns": [200.0, 310.0, 320.0, 210.0],
        }
    )


LATENCY_ROLE = "acme.standin.qp_latency"
"""A neutral publisher's role, filled only by the stub-discovered source."""


def _latency_report():
    """A per-fabric section whose one chart binds the stand-in role."""
    from fabricgym._domain.visualization import CdfSpec
    from fabricgym._reporting.report import Chart, Report, Section

    return Report(
        id="test.latency",
        title="Latency",
        sections=[
            Section(
                key="latency",
                title="Packet Latency",
                per_fabric=True,
                charts=[
                    Chart(
                        id="packet_latency_cdf",
                        chart=CdfSpec(
                            title="Per-QP latency",
                            role=LATENCY_ROLE,
                            columns=["latency_min_ns", "latency_avg_ns", "latency_max_ns"],
                            x_axis="Latency (ns)",
                        ),
                        placeholder="No latency data.",
                    )
                ],
            )
        ],
    )


def test_a_discovered_provider_fills_a_role_bound_chart_end_to_end(
    monkeypatch, _pristine_registries, sample_manifest, write_run, tmp_path
):
    """A chart bound to a role renders a provider's data, resolved only by
    discovery.

    The provider is a neutral stand-in published through a stub entry
    point, so this runs in a clean CI with no plugin installed and never
    skips. Nothing is hand-registered: the role and source reach the
    default registries the same way an installed distribution's would, and
    ``generate()`` is called with no ``extra_sources`` and no explicit
    registries.
    """
    from fabricgym._reporting import discovery
    from fabricgym._reporting.generate import generate
    from fabricgym._reporting.resolve import CORE_NAMESPACE, StoredRun
    from fabricgym._reporting.roles import RoleBinding, RoleSpec, default_role_registry
    from fabricgym._reporting.schema import Column, TableSchema
    from fabricgym._reporting.sources import SourceSpec
    from fabricgym._reporting.tables import default_source_registry

    role = RoleSpec(
        name=LATENCY_ROLE,
        version="1.0.0",
        schema=TableSchema(
            columns=[
                Column(name="latency_min_ns", dtype=float, unit="ns"),
                Column(name="latency_avg_ns", dtype=float, unit="ns"),
                Column(name="latency_max_ns", dtype=float, unit="ns"),
            ]
        ),
    )
    # `eligible_sources` matches a source to a run by the dotted segment
    # before its stem, so this name makes the source belong to workload
    # `standin` -- which is what the run below is tagged with.
    source = SourceSpec(
        name="acme.standin.qp",
        builder=lambda loader: _latency_frame(),
        provides=[RoleBinding(role=LATENCY_ROLE)],
    )
    monkeypatch.setattr(
        discovery,
        "entry_points",
        lambda *, group: {
            discovery.ROLES_GROUP: [_StubEntryPoint("standin", [role])],
            discovery.SOURCES_GROUP: [_StubEntryPoint("standin", [source])],
        }.get(group, []),
    )

    # Start from core alone, so this test behaves identically whatever is
    # installed alongside it. `_pristine_registries` puts both registries
    # back afterwards.
    default_role_registry._specs.clear()
    for name in list(default_source_registry._specs):
        if not name.startswith(f"{CORE_NAMESPACE}."):
            del default_source_registry._specs[name]

    sample_manifest.setdefault("tags", {})["workload"] = "standin"
    run = StoredRun.from_dir(write_run(sample_manifest, name="standin-run"))

    result = generate(_latency_report(), [run], output_dir=tmp_path / "out", interactive=True)

    # A figure in the digest means the chart drew data; a chart whose
    # binding resolved to nothing renders its placeholder and contributes no
    # digest entry at all. The section is `per_fabric`, so the key carries
    # the run label.
    key = f"packet_latency_cdf@{run.label}"
    assert key in result.figure_digest
    # And the drawn data is the provider's, not an empty frame: min, avg and
    # max as one trace each, four points apiece -- the table handed over.
    assert result.figure_digest[key]["points"] == [4, 4, 4]
