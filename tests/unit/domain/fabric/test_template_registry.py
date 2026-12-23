"""Tests for TemplateRegistry, TemplateParam, and TemplateDefinition."""

from __future__ import annotations

import pytest

from fabricgym._domain.fabric.graph import ExpandedGraph
from fabricgym._domain.fabric.templates.registry import (
    TemplateDefinition,
    TemplateParam,
    TemplateRegistry,
)


class _StubTemplate:
    def expand(self, **params: int) -> ExpandedGraph:
        return ExpandedGraph(nodes=[], links=[])


# ---------------------------------------------------------------------------
# TemplateParam
# ---------------------------------------------------------------------------


class TestTemplateParam:
    def test_required_param(self) -> None:
        p = TemplateParam(name="hosts", type=int, default=..., help="Number of hosts")
        assert p.name == "hosts"
        assert p.type is int
        assert p.default is ...
        assert p.min_value is None
        assert p.max_value is None

    def test_optional_with_default(self) -> None:
        p = TemplateParam(name="spines", type=int, default=2, help="Spine count")
        assert p.default == 2

    def test_min_value(self) -> None:
        p = TemplateParam(name="hosts", type=int, default=4, help="Hosts", min_value=2)
        assert p.min_value == 2

    def test_max_value(self) -> None:
        p = TemplateParam(name="hosts", type=int, default=4, help="Hosts", max_value=64)
        assert p.max_value == 64

    def test_defaults_to_none_bounds(self) -> None:
        p = TemplateParam(name="x", type=int, default=1, help="X")
        assert p.min_value is None
        assert p.max_value is None


# ---------------------------------------------------------------------------
# TemplateDefinition
# ---------------------------------------------------------------------------


class TestTemplateDefinition:
    def test_creation(self) -> None:
        defn = TemplateDefinition(
            vendor="fabricgym",
            name="clos",
            description="Clos topology",
            params=[],
            template_factory=_StubTemplate,
        )
        assert defn.vendor == "fabricgym"
        assert defn.name == "clos"

    def test_qualified_name(self) -> None:
        defn = TemplateDefinition(
            vendor="fabricgym",
            name="clos",
            description="Clos topology",
            params=[],
            template_factory=_StubTemplate,
        )
        assert defn.qualified_name == "fabricgym.clos"

    def test_description_stored(self) -> None:
        defn = TemplateDefinition(
            vendor="fabricgym",
            name="flat",
            description="Flat mesh",
            params=[],
            template_factory=_StubTemplate,
        )
        assert defn.description == "Flat mesh"

    def test_params_stored(self) -> None:
        params = [
            TemplateParam(name="hosts", type=int, default=4, help="Host count"),
        ]
        defn = TemplateDefinition(
            vendor="fabricgym",
            name="flat",
            description="Flat mesh",
            params=params,
            template_factory=_StubTemplate,
        )
        assert defn.params == params


# ---------------------------------------------------------------------------
# TemplateRegistry
# ---------------------------------------------------------------------------


def _make_defn(vendor: str = "fabricgym", name: str = "clos") -> TemplateDefinition:
    return TemplateDefinition(
        vendor=vendor,
        name=name,
        description=f"{vendor} {name}",
        params=[],
        template_factory=_StubTemplate,
    )


class TestTemplateRegistry:
    @pytest.fixture()
    def registry(self) -> TemplateRegistry:
        return TemplateRegistry()

    def test_register_and_get_by_short_name(self, registry: TemplateRegistry) -> None:
        defn = _make_defn()
        registry.register(defn)
        assert registry.get("clos") is defn

    def test_get_by_qualified_name(self, registry: TemplateRegistry) -> None:
        defn = _make_defn()
        registry.register(defn)
        assert registry.get("fabricgym.clos") is defn

    def test_get_unknown_raises_key_error(self, registry: TemplateRegistry) -> None:
        with pytest.raises(KeyError):
            registry.get("unknown")

    def test_all_returns_registered(self, registry: TemplateRegistry) -> None:
        d1 = _make_defn(name="clos")
        d2 = _make_defn(name="flat")
        registry.register(d1)
        registry.register(d2)
        result = registry.all()
        assert len(result) == 2
        assert d1 in result
        assert d2 in result

    def test_duplicate_qualified_name_raises(self, registry: TemplateRegistry) -> None:
        registry.register(_make_defn())
        with pytest.raises(ValueError, match="already registered"):
            registry.register(_make_defn())

    def test_same_short_name_different_vendor_allowed(self, registry: TemplateRegistry) -> None:
        registry.register(_make_defn(vendor="acme", name="clos"))
        registry.register(_make_defn(vendor="bigco", name="clos"))
        assert len(registry.all()) == 2

    def test_ambiguous_short_name_raises(self, registry: TemplateRegistry) -> None:
        registry.register(_make_defn(vendor="acme", name="clos"))
        registry.register(_make_defn(vendor="bigco", name="clos"))
        with pytest.raises(ValueError, match="Ambiguous"):
            registry.get("clos")

    def test_name_collisions(self, registry: TemplateRegistry) -> None:
        registry.register(_make_defn(vendor="acme", name="clos"))
        registry.register(_make_defn(vendor="bigco", name="clos"))
        registry.register(_make_defn(vendor="fabricgym", name="flat"))
        collisions = registry.name_collisions()
        assert "clos" in collisions
        assert len(collisions["clos"]) == 2
        assert "flat" not in collisions

    def test_cli_names_unique_short(self, registry: TemplateRegistry) -> None:
        defn = _make_defn(name="clos")
        registry.register(defn)
        names = registry.cli_names()
        assert "clos" in names
        assert names["clos"] is defn

    def test_cli_names_collisions_use_qualified(self, registry: TemplateRegistry) -> None:
        d1 = _make_defn(vendor="acme", name="clos")
        d2 = _make_defn(vendor="bigco", name="clos")
        registry.register(d1)
        registry.register(d2)
        names = registry.cli_names()
        assert "clos" not in names
        assert "acme.clos" in names
        assert "bigco.clos" in names

    def test_clear_removes_all(self, registry: TemplateRegistry) -> None:
        registry.register(_make_defn())
        registry.clear()
        assert registry.all() == []


class TestTemplatePluginDiscovery:
    def setup_method(self):
        self.registry = TemplateRegistry()

    def test_discover_builtin_plugins(self):
        """Built-in templates should be discoverable via entry points."""
        self.registry.discover_plugins()
        names = {d.name for d in self.registry.all()}
        assert "clos" in names
        assert "flat" in names
        assert "point_to_point" in names

    def test_discover_plugins_idempotent(self, caplog):
        """A second discover in one process re-loads the same definitions: no warning."""
        import logging

        self.registry.discover_plugins()
        first_count = len(self.registry.all())
        with caplog.at_level(logging.WARNING):
            self.registry.discover_plugins()
        assert caplog.records == []
        assert len(self.registry.all()) == first_count

    def test_discover_still_warns_on_a_real_collision(self, caplog):
        """A different definition already holding a built-in's qualified name still warns."""
        import logging

        impostor = TemplateDefinition(
            vendor="keysight",
            name="clos",
            description="not the built-in",
            params=[],
            template_factory=_StubTemplate,
        )
        self.registry.register(impostor)
        with caplog.at_level(logging.WARNING):
            self.registry.discover_plugins()
        assert "Template 'keysight.clos' is already registered" in caplog.text
        assert self.registry.get("keysight.clos") is impostor

    def test_all_builtins_are_keysight_vendor(self):
        """All built-in templates should be from the keysight vendor."""
        self.registry.discover_plugins()
        for defn in self.registry.all():
            assert defn.vendor == "keysight"
