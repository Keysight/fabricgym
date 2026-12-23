"""Tests for the `template_definition` export on built-in template modules."""

import pytest

from fabricgym._domain.fabric.templates.registry import TemplateDefinition


class TestClosDefinition:
    @pytest.fixture
    def defn(self):
        from fabricgym._domain.fabric.templates import clos

        return clos.template_definition

    def test_is_template_definition(self, defn):
        assert isinstance(defn, TemplateDefinition)

    def test_vendor(self, defn):
        assert defn.vendor == "keysight"

    def test_name(self, defn):
        assert defn.name == "clos"

    def test_qualified_name(self, defn):
        assert defn.qualified_name == "keysight.clos"

    def test_has_description(self, defn):
        assert defn.description

    def test_params_include_spines(self, defn):
        names = [p.name for p in defn.params]
        assert "spines" in names

    def test_params_include_leaves(self, defn):
        names = [p.name for p in defn.params]
        assert "leaves" in names

    def test_params_include_hosts_per_leaf(self, defn):
        names = [p.name for p in defn.params]
        assert "hosts_per_leaf" in names

    def test_spines_is_required(self, defn):
        spines = next(p for p in defn.params if p.name == "spines")
        assert spines.default is ...

    def test_spines_min_value(self, defn):
        spines = next(p for p in defn.params if p.name == "spines")
        assert spines.min_value == 1

    def test_hosts_per_leaf_default(self, defn):
        hpl = next(p for p in defn.params if p.name == "hosts_per_leaf")
        assert hpl.default == 0

    def test_hosts_per_leaf_min_value(self, defn):
        hpl = next(p for p in defn.params if p.name == "hosts_per_leaf")
        assert hpl.min_value == 0

    def test_factory_creates_clos_template(self, defn):
        from fabricgym._domain.fabric.templates.clos import ClosTemplate

        instance = defn.template_factory()
        assert isinstance(instance, ClosTemplate)

    def test_factory_instance_is_callable(self, defn):
        instance = defn.template_factory()
        assert callable(getattr(instance, "expand", None))

    def test_params_include_super_spines(self, defn):
        names = [p.name for p in defn.params]
        assert "super_spines" in names

    def test_super_spines_default(self, defn):
        ss = next(p for p in defn.params if p.name == "super_spines")
        assert ss.default == 0

    def test_super_spines_min_value(self, defn):
        ss = next(p for p in defn.params if p.name == "super_spines")
        assert ss.min_value == 0


class TestFlatDefinition:
    @pytest.fixture
    def defn(self):
        from fabricgym._domain.fabric.templates import flat

        return flat.template_definition

    def test_is_template_definition(self, defn):
        assert isinstance(defn, TemplateDefinition)

    def test_vendor(self, defn):
        assert defn.vendor == "keysight"

    def test_name(self, defn):
        assert defn.name == "flat"

    def test_qualified_name(self, defn):
        assert defn.qualified_name == "keysight.flat"

    def test_has_description(self, defn):
        assert defn.description

    def test_params_include_switches(self, defn):
        names = [p.name for p in defn.params]
        assert "switches" in names

    def test_params_include_hosts_per_switch(self, defn):
        names = [p.name for p in defn.params]
        assert "hosts_per_switch" in names

    def test_switches_is_required(self, defn):
        switches = next(p for p in defn.params if p.name == "switches")
        assert switches.default is ...

    def test_switches_min_value(self, defn):
        switches = next(p for p in defn.params if p.name == "switches")
        assert switches.min_value == 1

    def test_factory_creates_flat_template(self, defn):
        from fabricgym._domain.fabric.templates.flat import FlatTemplate

        instance = defn.template_factory()
        assert isinstance(instance, FlatTemplate)

    def test_factory_instance_is_callable(self, defn):
        instance = defn.template_factory()
        assert callable(getattr(instance, "expand", None))


class TestPointToPointDefinition:
    @pytest.fixture
    def defn(self):
        from fabricgym._domain.fabric.templates import point_to_point

        return point_to_point.template_definition

    def test_is_template_definition(self, defn):
        assert isinstance(defn, TemplateDefinition)

    def test_vendor(self, defn):
        assert defn.vendor == "keysight"

    def test_name(self, defn):
        assert defn.name == "point_to_point"

    def test_qualified_name(self, defn):
        assert defn.qualified_name == "keysight.point_to_point"

    def test_has_description(self, defn):
        assert defn.description

    def test_params_include_hosts(self, defn):
        names = [p.name for p in defn.params]
        assert "hosts" in names

    def test_hosts_default(self, defn):
        hosts = next(p for p in defn.params if p.name == "hosts")
        assert hosts.default == 2

    def test_hosts_min_value(self, defn):
        hosts = next(p for p in defn.params if p.name == "hosts")
        assert hosts.min_value == 2

    def test_hosts_max_value(self, defn):
        hosts = next(p for p in defn.params if p.name == "hosts")
        assert hosts.max_value == 2

    def test_factory_creates_point_to_point_template(self, defn):
        from fabricgym._domain.fabric.templates.point_to_point import PointToPointTemplate

        instance = defn.template_factory()
        assert isinstance(instance, PointToPointTemplate)

    def test_factory_instance_is_callable(self, defn):
        instance = defn.template_factory()
        assert callable(getattr(instance, "expand", None))


class TestRailOptimizedDefinition:
    @pytest.fixture
    def defn(self):
        from fabricgym._domain.fabric.templates.rail_optimized import template_definition

        return template_definition

    def test_exists(self, defn):
        assert isinstance(defn, TemplateDefinition)

    def test_name(self, defn):
        assert defn.vendor == "keysight"
        assert defn.name == "rail_optimized"

    def test_params(self, defn):
        param_names = [p.name for p in defn.params]
        assert "rails" in param_names
        assert "hosts" in param_names

    def test_rails_required(self, defn):
        rails_param = next(p for p in defn.params if p.name == "rails")
        assert rails_param.default is ...
        assert rails_param.min_value == 1

    def test_hosts_required(self, defn):
        hosts_param = next(p for p in defn.params if p.name == "hosts")
        assert hosts_param.default is ...
        assert hosts_param.min_value == 1

    def test_factory_creates_template(self, defn):
        from fabricgym._domain.fabric.templates.rail_optimized import RailOptimizedTemplate

        instance = defn.template_factory()
        assert isinstance(instance, RailOptimizedTemplate)
