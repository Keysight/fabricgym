"""``testing.plugin_problems``: every way core would refuse or drop a distribution's plugins."""

from __future__ import annotations

import importlib.metadata
from importlib.metadata import PackageNotFoundError
from types import SimpleNamespace

import pytest
from packaging.utils import canonicalize_name

from fabricgym import testing
from fabricgym._api_meta import ENTRY_POINT_GROUPS
from fabricgym._config.installation.components import SetupComponent
from fabricgym._domain.fabric.templates.registry import TemplateDefinition
from fabricgym._infrastructure.fabric.nos_registry import NosDefinition
from fabricgym._methodologies import plugin_check
from fabricgym._utils import plugin_namespaces
from fabricgym.reporting import (
    Report,
    RoleSpec,
    TableSchema,
    default_role_registry,
    default_source_registry,
)
from tests.unit.infrastructure import test_namespace_enforcement as builders

pytestmark = pytest.mark.unit

DIST = "fabricgym-acme"
OTHER = SimpleNamespace(name="fabricgym-other")


def _ep(group, name, value=None, *, load=None):
    return SimpleNamespace(
        group=group,
        name=name,
        value=f"acme.mod:{name}",
        load=load or (lambda: value),
    )


def _role(name):
    return RoleSpec(name=name, version="1.0.0", schema=TableSchema(columns=[]))


@pytest.fixture
def install(monkeypatch):
    """Install a fake ``fabricgym-acme`` publishing the given entry points.

    ``others`` are entry points of a different distribution: discovery sees them,
    ``distribution(DIST)`` does not list them.
    """
    plugin_namespaces.reset_namespace_table()

    def install(*eps, namespace="acme", others=()):
        dist = SimpleNamespace(name=DIST, entry_points=list(eps), metadata={"Name": DIST})
        for ep in eps:
            ep.dist = dist
        for ep in others:
            ep.dist = OTHER
        everything = [*eps, *others]
        real = importlib.metadata.distribution
        monkeypatch.setattr(
            importlib.metadata,
            "distribution",
            lambda name: dist if canonicalize_name(name) == DIST else real(name),
        )

        def by_group(group=None):
            return [ep for ep in everything if ep.group == group]

        for target in (
            "importlib.metadata.entry_points",
            "fabricgym._reporting.discovery.entry_points",
            "fabricgym._reporting.panels.entry_points",
        ):
            monkeypatch.setattr(target, by_group)
        monkeypatch.setattr(plugin_namespaces, "_declarations", lambda: [(DIST, namespace)])
        plugin_namespaces.reset_namespace_table()

    yield install
    plugin_namespaces.reset_namespace_table()


def test_clean_plugin_has_no_problems(install):
    install(
        _ep("fabricgym.roles", "roles", [_role("acme.role")]),
        _ep("fabricgym.reports", "report", Report(id="acme.report", title="r", sections=[])),
        _ep("fabricgym.namespace", "acme", SimpleNamespace()),
        _ep("fabricgym.site_files", "acme", lambda: {}),
        _ep("fabricgym.docs", "docs", SimpleNamespace()),
    )
    assert testing.plugin_problems(DIST) == []


def test_core_itself_has_no_problems():
    """Real discovery over core's own installed entry points, no fakes."""
    assert testing.plugin_problems("fabricgym") == []


@pytest.mark.parametrize("group", sorted(plugin_check.CORE_GROUPS))
def test_failing_load_is_reported(install, group):
    def boom():
        raise ImportError("boom")

    install(_ep(group, "bad", load=boom))
    problems = testing.plugin_problems(DIST)
    assert len(problems) == 1, problems
    assert problems[0].startswith(f"{group}:bad: ")
    assert "failed to load" in problems[0]
    assert "boom" in problems[0]


@pytest.mark.parametrize(
    ("group", "expected"),
    [
        ("fabricgym.reports", "Report"),
        ("fabricgym.roles", "RoleSpec"),
        ("fabricgym.sources", "SourceSpec"),
        ("fabricgym.panels", "Panel"),
        ("fabricgym.methodologies", "Methodology"),
        ("fabricgym.workloads", "WorkloadDefinition"),
        ("fabricgym.impairments", "ImpairmentDefinition"),
        ("fabricgym.fabric.templates", "TemplateDefinition"),
        ("fabricgym.nos", "NosDefinition"),
        ("fabricgym.setup", "SetupComponent"),
    ],
)
def test_wrong_type_is_reported(install, group, expected):
    install(_ep(group, "wrong", "a string"))
    problems = testing.plugin_problems(DIST)
    assert len(problems) == 1, problems
    assert problems[0].startswith(f"{group}:wrong: ")
    assert expected in problems[0]


def _nos_case(monkeypatch):
    return None, lambda n: NosDefinition(
        vendor=n.rpartition(".")[0], name=n.rpartition(".")[2], kind=n.rpartition(".")[2]
    )


@pytest.mark.parametrize(
    ("group", "case"),
    [
        ("fabricgym.reports", builders._reports),
        ("fabricgym.roles", builders._roles),
        ("fabricgym.sources", builders._sources),
        ("fabricgym.panels", builders._panels),
        ("fabricgym.methodologies", builders._methodologies),
        ("fabricgym.workloads", builders._workloads),
        ("fabricgym.impairments", builders._impairments),
        ("fabricgym.fabric.templates", builders._templates),
        ("fabricgym.nos", _nos_case),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_namespace_refusal_is_reported(install, monkeypatch, group, case):
    _, make = case(monkeypatch)
    install(_ep(group, "stray", make("other.thing")), _ep(group, "fine", make("acme.thing")))
    problems = testing.plugin_problems(DIST)
    assert len(problems) == 1, problems
    assert problems[0].startswith(f"{group}:stray: ")
    assert "may not register 'other.thing'" in problems[0]


def test_declaration_refusal_is_reported(install):
    install(_ep("fabricgym.namespace", "fabricgym.x", SimpleNamespace()), namespace="fabricgym.x")
    problems = testing.plugin_problems(DIST)
    assert any("reserved for FabricGym itself" in p for p in problems), problems


def test_unknown_group_is_reported(install):
    install(_ep("fabricgym.widgets", "w", object()))
    assert testing.plugin_problems(DIST) == ["fabricgym.widgets:w: core reads no such group"]


def test_groups_outside_fabricgym_are_ignored(install):
    install(_ep("console_scripts", "acme", load=lambda: 1 / 0))
    assert testing.plugin_problems(DIST) == []


def test_not_installed_raises():
    with pytest.raises(PackageNotFoundError):
        testing.plugin_problems("fabricgym-no-such-plugin-installed")


def test_name_collision_inside_the_distribution_is_reported(install):
    install(
        _ep("fabricgym.roles", "first", [_role("acme.role")]),
        _ep("fabricgym.roles", "second", [_role("acme.role")]),
    )
    problems = testing.plugin_problems(DIST)
    assert len(problems) == 1, problems
    assert problems[0].startswith("fabricgym.roles:second: ")


def test_template_whose_factory_has_no_expand_is_reported(install):
    defn = TemplateDefinition(
        vendor="acme", name="t", description="d", params=[], template_factory=object
    )
    install(_ep("fabricgym.fabric.templates", "t", defn))
    problems = testing.plugin_problems(DIST)
    assert len(problems) == 1, problems
    assert "expand" in problems[0]


def test_conflicting_nos_claims_are_reported(install):
    install(
        _ep("fabricgym.nos", "a", NosDefinition(vendor="acme", name="a", kind="same")),
        _ep("fabricgym.nos", "b", NosDefinition(vendor="acme", name="b", kind="same")),
    )
    problems = testing.plugin_problems(DIST)
    # Each definition claims the kind and the NOS name, so each loses twice.
    assert {p.split(":")[1] for p in problems} == {"a", "b"}
    assert len(problems) == 4
    assert all("claimed by more than one plugin" in p for p in problems)


def test_another_distributions_problems_are_not_reported(install):
    def boom():
        raise ImportError("not ours")

    install(
        _ep("fabricgym.roles", "roles", [_role("acme.role")]),
        others=[_ep("fabricgym.roles", "theirs", load=boom)],
    )
    assert testing.plugin_problems(DIST) == []


def test_problems_are_sorted(install):
    install(
        _ep("fabricgym.workloads", "z", "x"),
        _ep("fabricgym.reports", "a", "x"),
        _ep("fabricgym.widgets", "m", "x"),
    )
    problems = testing.plugin_problems(DIST)
    assert len(problems) == 3
    assert problems == sorted(problems)


def test_defaults_untouched(install):
    roles_before = default_role_registry.names()
    sources_before = default_source_registry.names()
    install(
        _ep("fabricgym.roles", "roles", [_role("acme.role")]),
        _ep("fabricgym.setup", "setup", SetupComponent(name=DIST)),
    )
    assert testing.plugin_problems(DIST) == []
    assert default_role_registry.names() == roles_before
    assert "acme.role" not in default_role_registry.names()
    assert default_source_registry.names() == sources_before


def test_core_groups_are_the_documented_ones():
    assert set(ENTRY_POINT_GROUPS) | {plugin_namespaces.NAMESPACE_GROUP} == set(
        plugin_check.CORE_GROUPS
    )


def test_setup_component_shadowed_by_another_distribution_is_reported(install):
    install(
        _ep("fabricgym.setup", "mine", SetupComponent(name="shared")),
        others=[_ep("fabricgym.setup", "theirs", SetupComponent(name="shared"))],
    )
    problems = testing.plugin_problems(DIST)
    assert len(problems) == 1, problems
    assert problems[0].startswith("fabricgym.setup:mine: ")
    assert "'theirs'" in problems[0]
    assert "fabricgym-other" in problems[0]


def test_setup_discovery_without_a_sink_still_keeps_the_last(install):
    from fabricgym._config.installation.components import discover_components

    first, last = SetupComponent(name="shared"), SetupComponent(name="shared")
    install(_ep("fabricgym.setup", "a", first), _ep("fabricgym.setup", "b", last))
    assert discover_components()[1:] == [last]
    assert discover_components()[1] is last


def test_losing_a_collision_to_core_registered_first_is_reported(monkeypatch, install):
    """Two plugins cannot share a namespace, so only core (unrestricted) can take a
    plugin's name first; discovery keeps the first and drops this distribution's."""
    theirs = _ep("fabricgym.roles", "core_role", [_role("acme.role")])
    mine = _ep("fabricgym.roles", "mine", [_role("acme.role")])
    install(mine)
    theirs.dist = SimpleNamespace(name="fabricgym")
    monkeypatch.setattr(
        "fabricgym._reporting.discovery.entry_points",
        lambda group=None: [theirs, mine] if group == "fabricgym.roles" else [],
    )
    assert testing.plugin_problems(DIST) == [
        "fabricgym.roles:mine: 'acme.role' is already registered by another entry point"
    ]
