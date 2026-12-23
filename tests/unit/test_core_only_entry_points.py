"""The session pin in tests/_core_only_entry_points.py: the suite sees core's plugins alone.

These pass trivially in a plugin-free venv; in one with plugins installed they
fail if the pin is missing, installed too late, or bypassed.
"""

from __future__ import annotations

import importlib.metadata

import pytest

from tests._core_only_entry_points import (
    CORE,
    core_only_distributions,
    core_only_entry_points,
)

pytestmark = pytest.mark.unit


def test_every_fabricgym_entry_point_is_cores() -> None:
    groups = [ep for ep in importlib.metadata.entry_points() if ep.group.startswith("fabricgym.")]
    assert groups, "core publishes fabricgym.* entry points; none were found"
    assert {ep.dist.name for ep in groups if ep.dist} == {CORE}
    workloads = importlib.metadata.entry_points(group="fabricgym.workloads")
    assert workloads and all(ep.dist and ep.dist.name == CORE for ep in workloads)


def test_no_plugin_distribution_is_listed() -> None:
    publishing = {
        d.metadata["Name"]
        for d in importlib.metadata.distributions()
        if any(ep.group.startswith("fabricgym.") for ep in d.entry_points)
    }
    assert publishing == {CORE}


def test_modules_that_bind_entry_points_by_name_got_the_pin() -> None:
    from fabricgym._reporting import discovery, panels

    assert discovery.entry_points is core_only_entry_points
    assert panels.entry_points is core_only_entry_points
    assert importlib.metadata.distributions is core_only_distributions


def test_the_default_workload_registry_holds_core_workloads_only() -> None:
    from fabricgym._domain.workloads.registry import default_registry

    default_registry.discover_plugins()
    origins = {default_registry.distribution_of(d.qualified_name) for d in default_registry.all()}
    assert origins <= {CORE, None}, origins


def test_installed_plugin_packages_is_empty() -> None:
    from fabricgym._infrastructure.plugin_packages import installed_plugin_packages

    assert installed_plugin_packages() == []
