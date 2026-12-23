"""Tests for Workload Registry."""

import pytest

from fabricgym._domain.workloads.registry import (
    _UNSET,
    ParamOverride,
    WorkloadCapability,
    WorkloadCategory,
    WorkloadDefinition,
    WorkloadParam,
    WorkloadRegistry,
)


class TestParamOverride:
    def test_defaults(self):
        override = ParamOverride()
        assert override.required is None
        assert override.hidden is False
        assert override.default is _UNSET

    def test_hide_param(self):
        override = ParamOverride(hidden=True)
        assert override.hidden is True

    def test_override_required(self):
        override = ParamOverride(required=False)
        assert override.required is False

    def test_override_default(self):
        override = ParamOverride(default="custom")
        assert override.default == "custom"


class TestWorkloadCategory:
    def test_categories_exist(self):
        assert WorkloadCategory.COLLECTIVE == "collective"
        assert WorkloadCategory.BANDWIDTH == "bandwidth"
        assert WorkloadCategory.INCAST == "incast"
        assert WorkloadCategory.BISECTION == "bisection"


class TestWorkloadCapability:
    def test_capability_with_subtypes(self):
        cap = WorkloadCapability(
            category=WorkloadCategory.COLLECTIVE,
            subtypes=frozenset({"allreduce", "all_to_all"}),
        )
        assert cap.category == WorkloadCategory.COLLECTIVE
        assert "allreduce" in cap.subtypes

    def test_capability_without_subtypes_means_all(self):
        cap = WorkloadCapability(category=WorkloadCategory.COLLECTIVE)
        assert cap.subtypes is None  # None = all subtypes

    def test_matches_same_category(self):
        cap = WorkloadCapability(
            category=WorkloadCategory.COLLECTIVE,
            subtypes=frozenset({"allreduce", "all_to_all"}),
        )
        assert cap.matches(WorkloadCategory.COLLECTIVE) is True
        assert cap.matches(WorkloadCategory.BANDWIDTH) is False

    def test_matches_with_subtype(self):
        cap = WorkloadCapability(
            category=WorkloadCategory.COLLECTIVE,
            subtypes=frozenset({"allreduce", "all_to_all"}),
        )
        assert cap.matches(WorkloadCategory.COLLECTIVE, "allreduce") is True
        assert cap.matches(WorkloadCategory.COLLECTIVE, "broadcast") is False

    def test_matches_none_subtypes_matches_all(self):
        cap = WorkloadCapability(category=WorkloadCategory.COLLECTIVE)
        assert cap.matches(WorkloadCategory.COLLECTIVE, "anything") is True


class TestWorkloadParam:
    def test_param_with_choices(self):
        param = WorkloadParam(
            name="collective",
            type=str,
            default="allreduce",
            help="Collective type",
            choices=["allreduce", "all_to_all"],
        )
        assert param.name == "collective"
        assert param.choices == ["allreduce", "all_to_all"]

    def test_required_param(self):
        param = WorkloadParam(
            name="config",
            type=str,
            default=...,
            help="Config file path",
        )
        assert param.default is ...


class TestWorkloadDefinition:
    def _make_definition(self, vendor="testvendor", name="test"):
        return WorkloadDefinition(
            vendor=vendor,
            name=name,
            description="Test workload",
            provides=[WorkloadCapability(category=WorkloadCategory.BANDWIDTH)],
            params=[],
            runner_factory=lambda **kw: None,
        )

    def test_create_definition(self):
        defn = self._make_definition()
        assert defn.name == "test"
        assert defn.vendor == "testvendor"
        assert defn.qualified_name == "testvendor.test"
        assert defn.requires_topology is True
        assert defn.min_endpoints == 2

    def test_shared_overrides_default_empty(self):
        defn = self._make_definition()
        assert defn.shared_overrides == {}

    def test_shared_overrides(self):
        defn = WorkloadDefinition(
            vendor="test",
            name="test",
            description="Test",
            provides=[],
            params=[],
            runner_factory=lambda **kw: None,
            shared_overrides={"topology": ParamOverride(required=False)},
        )
        assert defn.shared_overrides["topology"].required is False


class TestWorkloadRegistry:
    def setup_method(self):
        self.registry = WorkloadRegistry()

    def test_register_and_get_by_short_name(self):
        defn = WorkloadDefinition(
            vendor="keysight",
            name="test",
            description="Test",
            provides=[WorkloadCapability(category=WorkloadCategory.BANDWIDTH)],
            params=[],
            runner_factory=lambda **kw: None,
        )
        self.registry.register(defn)
        assert self.registry.get("test") is defn

    def test_register_and_get_by_qualified_name(self):
        defn = WorkloadDefinition(
            vendor="keysight",
            name="test",
            description="Test",
            provides=[WorkloadCapability(category=WorkloadCategory.BANDWIDTH)],
            params=[],
            runner_factory=lambda **kw: None,
        )
        self.registry.register(defn)
        assert self.registry.get("keysight.test") is defn

    def test_get_unknown_raises(self):
        with pytest.raises(KeyError):
            self.registry.get("nonexistent")

    def test_all_returns_registered(self):
        defn = WorkloadDefinition(
            vendor="keysight",
            name="test",
            description="Test",
            provides=[WorkloadCapability(category=WorkloadCategory.BANDWIDTH)],
            params=[],
            runner_factory=lambda **kw: None,
        )
        self.registry.register(defn)
        assert defn in self.registry.all()

    def test_duplicate_qualified_name_rejected(self):
        defn1 = WorkloadDefinition(
            vendor="keysight",
            name="dupe",
            description="First",
            provides=[],
            params=[],
            runner_factory=lambda **kw: None,
        )
        defn2 = WorkloadDefinition(
            vendor="keysight",
            name="dupe",
            description="Second",
            provides=[],
            params=[],
            runner_factory=lambda **kw: None,
        )
        self.registry.register(defn1)
        with pytest.raises(ValueError, match="already registered"):
            self.registry.register(defn2)

    def test_same_short_name_different_vendor_allowed(self):
        defn1 = WorkloadDefinition(
            vendor="keysight",
            name="widget",
            description="Keysight Widget",
            provides=[],
            params=[],
            runner_factory=lambda **kw: None,
        )
        defn2 = WorkloadDefinition(
            vendor="acme",
            name="widget",
            description="Acme Widget",
            provides=[],
            params=[],
            runner_factory=lambda **kw: None,
        )
        self.registry.register(defn1)
        self.registry.register(defn2)  # Should not raise

    def test_ambiguous_short_name_raises(self):
        defn1 = WorkloadDefinition(
            vendor="keysight",
            name="widget",
            description="Keysight Widget",
            provides=[],
            params=[],
            runner_factory=lambda **kw: None,
        )
        defn2 = WorkloadDefinition(
            vendor="acme",
            name="widget",
            description="Acme Widget",
            provides=[],
            params=[],
            runner_factory=lambda **kw: None,
        )
        self.registry.register(defn1)
        self.registry.register(defn2)
        with pytest.raises(ValueError, match="[Aa]mbiguous"):
            self.registry.get("widget")
        assert self.registry.get("keysight.widget") is defn1
        assert self.registry.get("acme.widget") is defn2

    def test_name_collisions(self):
        defn1 = WorkloadDefinition(
            vendor="keysight",
            name="widget",
            description="1",
            provides=[],
            params=[],
            runner_factory=lambda **kw: None,
        )
        defn2 = WorkloadDefinition(
            vendor="acme",
            name="widget",
            description="2",
            provides=[],
            params=[],
            runner_factory=lambda **kw: None,
        )
        self.registry.register(defn1)
        self.registry.register(defn2)
        collisions = self.registry.name_collisions()
        assert "widget" in collisions
        assert len(collisions["widget"]) == 2

    def test_runners_for_category(self):
        defn = WorkloadDefinition(
            vendor="keysight",
            name="coll",
            description="Collective",
            provides=[
                WorkloadCapability(
                    category=WorkloadCategory.COLLECTIVE,
                    subtypes=frozenset({"allreduce", "all_to_all"}),
                )
            ],
            params=[],
            runner_factory=lambda **kw: None,
        )
        self.registry.register(defn)

        results = self.registry.runners_for(WorkloadCategory.COLLECTIVE)
        assert defn in results

        results = self.registry.runners_for(WorkloadCategory.COLLECTIVE, subtype="allreduce")
        assert defn in results

        results = self.registry.runners_for(WorkloadCategory.COLLECTIVE, subtype="broadcast")
        assert defn not in results

    def test_runners_for_none_subtypes_matches_all(self):
        """A definition with subtypes=None matches any subtype query."""
        defn = WorkloadDefinition(
            vendor="keysight",
            name="general",
            description="General",
            provides=[WorkloadCapability(category=WorkloadCategory.COLLECTIVE)],
            params=[],
            runner_factory=lambda **kw: None,
        )
        self.registry.register(defn)

        results = self.registry.runners_for(WorkloadCategory.COLLECTIVE, subtype="anything")
        assert defn in results

    def test_cli_names_unique_short_names(self):
        defn = WorkloadDefinition(
            vendor="keysight",
            name="widget",
            description="Widget",
            provides=[],
            params=[],
            runner_factory=lambda **kw: None,
        )
        self.registry.register(defn)
        cli = self.registry.cli_names()
        assert "widget" in cli
        assert cli["widget"] is defn

    def test_cli_names_collision_uses_qualified(self):
        defn1 = WorkloadDefinition(
            vendor="keysight",
            name="widget",
            description="1",
            provides=[],
            params=[],
            runner_factory=lambda **kw: None,
        )
        defn2 = WorkloadDefinition(
            vendor="acme",
            name="widget",
            description="2",
            provides=[],
            params=[],
            runner_factory=lambda **kw: None,
        )
        self.registry.register(defn1)
        self.registry.register(defn2)
        cli = self.registry.cli_names()
        assert "widget" not in cli
        assert "keysight.widget" in cli
        assert "acme.widget" in cli


class TestPluginDiscovery:
    def setup_method(self):
        self.registry = WorkloadRegistry()

    def test_discover_builtin_plugins(self):
        """Built-in workloads should be discoverable via entry points."""
        self.registry.discover_plugins()
        names = {d.name for d in self.registry.all()}
        assert "connectivity" in names
        assert "traffic" in names
        assert "traffic" in names

    def test_discover_plugins_idempotent(self, caplog):
        """Double-calling discover should silently skip already-loaded
        plugins -- no warnings, no load_failures entries, no crash.

        discover_plugins() is called unconditionally in several places now
        (the documented remedy for a registry-prepopulation bug), so a
        normal run discovers twice per process; the second pass must not
        pollute load_failures or spam warnings for every already-loaded
        plugin.
        """
        import logging

        self.registry.discover_plugins()
        first_count = len(self.registry.all())
        with caplog.at_level(logging.WARNING):
            self.registry.discover_plugins()
        assert "already registered" not in caplog.text
        assert len(self.registry.all()) == first_count
        assert self.registry.load_failures == {}

    def test_discover_plugins_genuine_collision_still_warns(self, monkeypatch, caplog):
        """A true collision -- two different entry points claiming the same
        qualified name -- must still warn and record a load_failures entry.
        Only re-discovery of the *same* definition object is silent."""
        import logging

        first = WorkloadDefinition(
            vendor="acme",
            name="thing",
            description="first",
            provides=[],
            params=[],
            runner_factory=lambda ctx: None,
        )
        second = WorkloadDefinition(
            vendor="acme",
            name="thing",
            description="second, different object, same qualified name",
            provides=[],
            params=[],
            runner_factory=lambda ctx: None,
        )

        class _EntryPoint:
            def __init__(self, name, defn):
                self.name = name
                self._defn = defn

            def load(self):
                return self._defn

        monkeypatch.setattr(
            "fabricgym._domain.workloads.registry.importlib.metadata.entry_points",
            lambda group=None: [
                _EntryPoint("acme_thing_v1", first),
                _EntryPoint("acme_thing_v2", second),
            ],
        )

        with caplog.at_level(logging.WARNING):
            self.registry.discover_plugins()

        assert self.registry.get("acme.thing") is first
        assert "acme_thing_v2" in self.registry.load_failures
        assert "already registered" in self.registry.load_failures["acme_thing_v2"]
        assert "already registered" in caplog.text

    def test_discover_plugins_records_load_failures(self, monkeypatch):
        """A plugin entry point that raises on load() should be recorded in
        load_failures, not just logged and forgotten — the CLI needs this to
        surface a real error instead of 'No such command'."""

        class _FailingEntryPoint:
            name = "broken_plugin"

            def load(self):
                raise RuntimeError("boom")

        monkeypatch.setattr(
            "fabricgym._domain.workloads.registry.importlib.metadata.entry_points",
            lambda group=None: [_FailingEntryPoint()],
        )

        self.registry.discover_plugins()

        assert "broken_plugin" in self.registry.load_failures
        assert "boom" in self.registry.load_failures["broken_plugin"]

    def test_clear_resets_load_failures(self, monkeypatch):
        """clear() must reset load_failures along with the workload map,
        otherwise stale failures from a previous discovery leak into tests
        that reuse the registry."""

        class _FailingEntryPoint:
            name = "broken_plugin"

            def load(self):
                raise RuntimeError("boom")

        monkeypatch.setattr(
            "fabricgym._domain.workloads.registry.importlib.metadata.entry_points",
            lambda group=None: [_FailingEntryPoint()],
        )

        self.registry.discover_plugins()
        assert self.registry.load_failures

        self.registry.clear()
        assert self.registry.load_failures == {}


def test_runner_factory_invoked_with_runtime_context():
    """Plugins receive a RuntimeContext at instantiation time. Built-in
    workloads use whatever fields they need; the factory contract is
    one ctx argument."""
    from fabricgym._domain.workloads.registry import default_registry
    from fabricgym._domain.workloads.runtime import RuntimeContext

    default_registry.clear()
    default_registry.discover_plugins()

    ctx = RuntimeContext(credential_store=None, save_process_logs=True)

    # Iterate every registered built-in: each factory must accept a ctx.
    for defn in default_registry.all():
        runner = defn.runner_factory(ctx)
        assert runner is not None, f"factory for {defn.qualified_name} returned None"


class TestRegistryClear:
    def test_clear_removes_all(self):
        registry = WorkloadRegistry()
        registry.register(
            WorkloadDefinition(
                vendor="test",
                name="test",
                description="Test",
                provides=[],
                params=[],
                runner_factory=lambda **kw: None,
            )
        )
        assert len(registry.all()) == 1
        registry.clear()
        assert len(registry.all()) == 0


class TestWorkloadDefinitionIsLossless:
    """is_lossless is a declarative property on WorkloadDefinition.

    Plugins (built-in and third-party) opt in by setting is_lossless=True
    on their definition. Default is False (best-effort transport).
    """

    def test_workload_definition_is_lossless_default_false(self):
        """Plugins must opt-in to lossless; default is False (best-effort transport)."""

        def _runner_factory():
            return None  # placeholder

        defn = WorkloadDefinition(
            vendor="test",
            name="x",
            description="t",
            provides=[WorkloadCapability(category=WorkloadCategory.BANDWIDTH)],
            params=[],
            runner_factory=_runner_factory,
        )
        assert defn.is_lossless is False

    def test_workload_definition_is_lossless_can_be_true(self):
        defn = WorkloadDefinition(
            vendor="test",
            name="y",
            description="t",
            provides=[WorkloadCapability(category=WorkloadCategory.COLLECTIVE)],
            params=[],
            runner_factory=lambda: None,
            is_lossless=True,
        )
        assert defn.is_lossless is True
