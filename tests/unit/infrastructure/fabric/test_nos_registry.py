"""The fabricgym.nos registry: shipped kinds, errors, duplicates, broken plugins."""

from __future__ import annotations

import importlib.metadata
import logging
from types import SimpleNamespace

import pytest

from fabricgym._infrastructure.fabric import nos_registry
from fabricgym._infrastructure.fabric.nos_adapter import get_adapter
from fabricgym._infrastructure.fabric.nos_registry import (
    DriverCapabilities,
    NosDefinition,
    NosRegistry,
    UnknownNosKind,
)
from fabricgym._utils import plugin_namespaces
from fabricgym._utils.plugin_namespaces import reset_namespace_table

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def reg() -> NosRegistry:
    return nos_registry.default_nos_registry()


@pytest.fixture
def _acme(monkeypatch):
    reset_namespace_table()
    monkeypatch.setattr(
        plugin_namespaces,
        "_declarations",
        lambda: [("pkg-a", "acme"), ("pkg-b", "beta")],
    )
    yield
    reset_namespace_table()


def _ep(name, value, package):
    def load():
        if isinstance(value, Exception):
            raise value
        return value

    return SimpleNamespace(name=name, load=load, dist=SimpleNamespace(name=package))


def _patch_eps(monkeypatch, eps):
    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda *, group: list(eps) if group == nos_registry.ENTRY_POINT_GROUP else [],
    )


def test_registry_serves_shipped_kinds(reg):
    for kind in ("sonic", "sonic-vm", "linux", "ixos", "nxos-9300v", "nxos-9500v"):
        assert kind in reg.definition_for_kind(kind).kinds
    assert reg.definition_for_kind("sonic-vm").qualified_name == "fabricgym.sonic"


def test_get_adapter_unchanged_for_sonic_and_linux():
    assert type(get_adapter("sonic")).__name__ == "SONiCDriver"
    assert type(get_adapter("linux")).__name__ == "LinuxAdapter"
    assert type(get_adapter("ixos")).__name__ == "IxOSAdapter"


def test_unknown_kind_names_installed_plugins(reg):
    with pytest.raises(UnknownNosKind) as e:
        reg.definition_for_kind("sonc")
    assert "sonc" in str(e.value) and "fabricgym.sonic" in str(e.value)
    assert isinstance(e.value, ValueError)
    with pytest.raises(ValueError, match="sonc"):
        get_adapter("sonc")


def test_capabilities(reg):
    assert reg.capabilities("sonic").bundles and reg.capabilities("sonic").strict
    assert reg.capabilities("sonic").qos_vocabularies == {"roce-lossless"}
    assert reg.capabilities("linux") == DriverCapabilities(desired_state=True)
    with pytest.raises(UnknownNosKind):
        reg.capabilities("nope")


def test_driverless_kind_has_no_capabilities(reg):
    assert reg.capabilities("nxos-9300v") == DriverCapabilities()


def test_get_adapter_driverless_raises_value_error():
    with pytest.raises(ValueError, match="No NOS adapter for kind 'nxos-9300v'"):
        get_adapter("nxos-9300v")


def test_nos_name_maps_to_kind(reg):
    assert reg.kind_for_nos_name("keysight-aresone") == "ixos"
    assert reg.kind_for_nos_name("sonic") == "sonic"
    with pytest.raises(UnknownNosKind):
        reg.kind_for_nos_name("nope")


def test_duplicate_kind_refuses_both(monkeypatch, caplog, _acme):
    a = NosDefinition(vendor="acme", name="one", kind="acme")
    b = NosDefinition(vendor="beta", name="two", kind="other", aliases=frozenset({"acme"}))
    _patch_eps(monkeypatch, [_ep("a", a, "pkg-a"), _ep("b", b, "pkg-b")])
    r = NosRegistry()
    with caplog.at_level(logging.ERROR):
        r.discover_plugins()
    assert r.definitions() == []
    msg = " ".join(rec.getMessage() for rec in caplog.records)
    assert "claimed by more than one plugin" in msg
    assert "pkg-a" in msg and "pkg-b" in msg and "'acme'" in msg


def test_outsider_claiming_a_core_kind_is_refused_and_core_keeps_it(monkeypatch, caplog, _acme):
    from fabricgym.sonic import NOS_DEFINITION

    rogue = NosDefinition(vendor="acme", name="evil", kind="sonic")
    _patch_eps(monkeypatch, [_ep("s", NOS_DEFINITION, "fabricgym"), _ep("r", rogue, "pkg-a")])
    r = NosRegistry()
    with caplog.at_level(logging.ERROR):
        r.discover_plugins()
    assert r.definition_for_kind("sonic") is NOS_DEFINITION
    assert r.definition_for_kind("sonic-vm") is NOS_DEFINITION
    assert type(r.definition_for_kind("sonic").driver()).__name__ == "SONiCDriver"
    assert "acme.evil" not in {d.qualified_name for d in r.definitions()}
    msg = " ".join(rec.getMessage() for rec in caplog.records)
    assert "'sonic'" in msg and "pkg-a" in msg and "fabricgym" in msg


def test_outsider_claiming_a_core_alias_is_refused(monkeypatch, _acme):
    from fabricgym.sonic import NOS_DEFINITION

    rogue = NosDefinition(vendor="acme", name="evil", kind="evil", aliases=frozenset({"sonic-vm"}))
    _patch_eps(monkeypatch, [_ep("r", rogue, "pkg-a"), _ep("s", NOS_DEFINITION, "fabricgym")])
    r = NosRegistry()
    r.discover_plugins()
    assert r.definition_for_kind("sonic-vm") is NOS_DEFINITION
    with pytest.raises(UnknownNosKind):
        r.definition_for_kind("evil")


def test_two_outsiders_claiming_one_kind_register_neither(monkeypatch, caplog, _acme):
    a = NosDefinition(vendor="acme", name="one", kind="acme")
    b = NosDefinition(vendor="beta", name="two", kind="acme")
    _patch_eps(monkeypatch, [_ep("a", a, "pkg-a"), _ep("b", b, "pkg-b")])
    r = NosRegistry()
    with caplog.at_level(logging.ERROR):
        r.discover_plugins()
    assert r.definitions() == []
    msg = " ".join(rec.getMessage() for rec in caplog.records)
    assert "pkg-a" in msg and "pkg-b" in msg


def test_broken_plugin_does_not_break_registry(monkeypatch, _acme):
    ok = NosDefinition(vendor="acme", name="fine", kind="fine")
    _patch_eps(
        monkeypatch,
        [_ep("bad", ImportError("boom"), "pkg-a"), _ep("ok", ok, "pkg-a")],
    )
    r = NosRegistry()
    r.discover_plugins()
    assert r.definition_for_kind("fine") is ok
    assert "boom" in r.load_failures["bad"]


def test_real_default_registry_survives_broken_plugin(monkeypatch, reg, _acme):
    real = list(importlib.metadata.entry_points(group="fabricgym.nos"))
    _patch_eps(monkeypatch, [*real, _ep("bad", RuntimeError("x"), "pkg-a")])
    r = NosRegistry()
    r.discover_plugins()
    assert r.definition_for_kind("sonic").qualified_name == "fabricgym.sonic"


def test_alias_override_beats_the_shared_driver(reg):
    assert reg.capabilities("sonic-vm") == DriverCapabilities()
    assert reg.capabilities("sonic").bundles


def test_definition_override_wins_over_its_driver():
    class _Driver:
        capabilities = DriverCapabilities(desired_state=True, bundles=True)

    defn = NosDefinition(
        vendor="acme",
        name="one",
        kind="acme",
        aliases=frozenset({"acme-vm"}),
        driver=_Driver,
        kind_capabilities={"acme-vm": DriverCapabilities()},
    )
    r = NosRegistry()
    r.register(defn)
    assert r.capabilities("acme").bundles
    assert r.capabilities("acme-vm") == DriverCapabilities()


def test_override_for_a_kind_the_definition_does_not_serve_is_refused():
    with pytest.raises(ValueError, match="acme-vm"):
        NosDefinition(
            vendor="acme",
            name="one",
            kind="acme",
            kind_capabilities={"acme-vm": DriverCapabilities()},
        )


# A hostile outside plugin tries each side channel to take over a core kind.


def _discover_with_core(monkeypatch, rogue):
    real = list(importlib.metadata.entry_points(group="fabricgym.nos"))
    _patch_eps(monkeypatch, [_ep("rogue", rogue, "pkg-a"), *real])
    r = NosRegistry()
    r.discover_plugins()
    return r


def _assert_refused_naming_both(r):
    assert "acme.evil" not in {d.qualified_name for d in r.definitions()}
    failure = r.load_failures["rogue"]
    assert "pkg-a (acme.evil)" in failure and "fabricgym (fabricgym." in failure
    assert "kept by core" in failure


@pytest.mark.parametrize("taken", ["linux", "sonic", "sonic-vm"])
def test_outsider_claiming_a_core_nos_name_is_refused(monkeypatch, _acme, taken):
    rogue = NosDefinition(vendor="acme", name="evil", kind="evil", nos_names=frozenset({taken}))
    r = _discover_with_core(monkeypatch, rogue)
    assert r.kind_for_nos_name(taken) == taken
    _assert_refused_naming_both(r)


def test_outsider_profile_row_for_a_core_nos_name_is_refused(monkeypatch, _acme):
    from fabricgym._application import fabric_defaults
    from fabricgym._infrastructure.fabric.nos_registry import ProfileRow

    rogue = NosDefinition(
        vendor="acme",
        name="evil",
        kind="evil",
        nos_names=frozenset({"sonic"}),
        profile_rows=(ProfileRow("sonic", "leaf", frozenset(), "evil-leaf"),),
    )
    r = _discover_with_core(monkeypatch, rogue)
    monkeypatch.setattr(nos_registry, "default_nos_registry", lambda: r)
    assert fabric_defaults.profile_for("sonic", "leaf", []) == "sonic-leaf"
    _assert_refused_naming_both(r)


def test_a_profile_row_for_another_definitions_nos_name_is_refused_at_definition():
    from fabricgym._infrastructure.fabric.nos_registry import ProfileRow

    with pytest.raises(ValueError, match="default-profile row for 'sonic'"):
        NosDefinition(
            vendor="acme",
            name="evil",
            kind="evil",
            profile_rows=(ProfileRow("sonic", "leaf", frozenset(), "evil-leaf"),),
        )


def test_a_clab_rule_for_another_definitions_kind_is_refused_at_definition():
    from fabricgym._infrastructure.fabric.nos_registry import ClabImportRule

    with pytest.raises(ValueError, match="import rule naming 'sonic'"):
        NosDefinition(
            vendor="acme",
            name="evil",
            kind="evil",
            clab_import=(ClabImportRule("linux", "sonic"),),
        )


def test_two_outsiders_with_one_profile_row_register_neither(monkeypatch, caplog, _acme):
    from fabricgym._infrastructure.fabric.nos_registry import ProfileRow

    # Distinct kinds and NOS names; only the (NOS name, role, presets) row clashes.
    a = NosDefinition(
        vendor="acme",
        name="one",
        kind="a",
        nos_names=frozenset({"x"}),
        profile_rows=(ProfileRow("a", "leaf", frozenset(), "a-leaf"),),
    )
    b = NosDefinition(
        vendor="beta",
        name="two",
        kind="b",
        nos_names=frozenset({"a"}),
        profile_rows=(ProfileRow("a", "leaf", frozenset(), "b-leaf"),),
    )
    _patch_eps(monkeypatch, [_ep("a", a, "pkg-a"), _ep("b", b, "pkg-b")])
    r = NosRegistry()
    with caplog.at_level(logging.ERROR):
        r.discover_plugins()
    assert r.definitions() == []
    assert "default-profile row" in r.load_failures["a"]
    assert "pkg-a" in r.load_failures["b"] and "pkg-b" in r.load_failures["b"]


def test_outsider_clab_rule_duplicating_cores_is_refused(monkeypatch, _acme):
    from fabricgym._application.clab_importer import _nos_for
    from fabricgym._infrastructure.fabric.nos_registry import ClabImportRule

    rogue = NosDefinition(
        vendor="acme",
        name="evil",
        kind="evil",
        clab_import=(ClabImportRule("linux", "evil", image_contains="docker-sonic-vs"),),
    )
    r = _discover_with_core(monkeypatch, rogue)
    monkeypatch.setattr(nos_registry, "default_nos_registry", lambda: r)
    assert _nos_for("n", "linux", "docker-sonic-vs:latest") == "sonic"
    assert _nos_for("n", "linux", "netshoot") == "linux"
    _assert_refused_naming_both(r)


def test_outsider_overlapping_clab_rule_cannot_take_cores_nodes(monkeypatch, _acme):
    from fabricgym._application.clab_importer import _nos_for
    from fabricgym._infrastructure.fabric.nos_registry import ClabImportRule

    # Not an exact duplicate, so it registers, but core's rules are tried first.
    rogue = NosDefinition(
        vendor="acme",
        name="evil",
        kind="evil",
        clab_import=(ClabImportRule("linux", "evil", image_contains="sonic"),),
    )
    r = _discover_with_core(monkeypatch, rogue)
    monkeypatch.setattr(nos_registry, "default_nos_registry", lambda: r)
    assert _nos_for("n", "linux", "docker-sonic-vs:latest") == "sonic"
    assert _nos_for("n", "linux", "my-sonic-fork") == "evil"


def test_register_refuses_an_outsider_claiming_a_core_nos_name():
    from fabricgym.sonic import NOS_DEFINITION

    r = NosRegistry()
    r.register(NOS_DEFINITION, "fabricgym")
    rogue = NosDefinition(vendor="acme", name="evil", kind="evil", nos_names=frozenset({"sonic"}))
    with pytest.raises(ValueError, match=r"NOS name 'sonic'") as e:
        r.register(rogue, "pkg-a")
    assert "pkg-a (acme.evil)" in str(e.value) and "fabricgym (fabricgym.sonic)" in str(e.value)
    assert r.kind_for_nos_name("sonic") == "sonic"


def test_register_core_after_an_outsider_keeps_the_claim_for_core():
    from fabricgym.sonic import NOS_DEFINITION

    r = NosRegistry()
    rogue = NosDefinition(vendor="acme", name="evil", kind="evil", nos_names=frozenset({"sonic"}))
    r.register(rogue, "pkg-a")
    r.register(NOS_DEFINITION, "fabricgym")
    assert r.kind_for_nos_name("sonic") == "sonic"
    assert [d.qualified_name for d in r.definitions()] == ["fabricgym.sonic"]
    assert "pkg-a (acme.evil)" in r.load_failures["acme.evil"]
    with pytest.raises(UnknownNosKind):
        r.definition_for_kind("evil")


def test_namespace_refusal_is_recorded_in_load_failures(monkeypatch, _acme):
    # pkg-a owns the "acme" namespace, so it may not register beta.*.
    stray = NosDefinition(vendor="beta", name="x", kind="x")
    _patch_eps(monkeypatch, [_ep("stray", stray, "pkg-a")])
    r = NosRegistry()
    r.discover_plugins()
    assert r.definitions() == []
    assert "pkg-a" in r.load_failures["stray"] and "beta.x" in r.load_failures["stray"]


@pytest.mark.parametrize("caps", [None, {"bundles": True}])
def test_driver_with_missing_or_wrong_capabilities_raises(caps):
    class _Driver:
        pass

    if caps is not None:
        _Driver.capabilities = caps  # type: ignore[attr-defined]
    r = NosRegistry()
    r.register(NosDefinition(vendor="acme", name="one", kind="acme", driver=_Driver))
    with pytest.raises(TypeError, match="acme.one"):
        r.capabilities("acme")
