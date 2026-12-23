"""A run's plugin provenance, and the plugin namespaces installed now.

A run's manifest records which plugin packages were installed
(``environment.plugins``) and which distribution owned each plugin namespace
the run's data came from (``plugin_owners``). ``plugin_provenance`` reads both
back; ``installed_plugin_packages`` and ``installed_namespaces`` describe the
current installation, so a caller can tell what a run needed that is no
longer installed.
"""

from __future__ import annotations

import importlib.metadata
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from packaging.utils import canonicalize_name

from fabricgym._domain.schemas_v3 import PluginPackage
from fabricgym._domain.workloads.registry import (
    ENTRY_POINT_GROUP,
    WorkloadDefinition,
    WorkloadRegistry,
)
from fabricgym._infrastructure import plugin_packages
from fabricgym._infrastructure.workloads.callback import register_callback_definition
from fabricgym._utils.plugin_namespaces import CORE_PACKAGE, namespace_table

__all__ = [
    "PluginPackage",
    "PluginProvenance",
    "installed_namespaces",
    "installed_plugin_packages",
    "namespace_installed",
    "plugin_provenance",
]


@dataclass(frozen=True)
class PluginProvenance:
    """The plugin packages a run was recorded with, and the owner of each plugin namespace it used.

    Read from a manifest by
    [`plugin_provenance`][fabricgym.runs.plugin_provenance].

    Since: v1.0.0
    """

    packages: tuple[PluginPackage, ...]
    """The installed plugin packages, sorted by name; empty when the manifest lists none."""
    owners: Mapping[str, str | None]
    """Each plugin namespace the run used, mapped to the distribution that owned it, or `None` when no installed distribution did."""


def plugin_provenance(manifest: Mapping[str, Any] | None) -> PluginProvenance | None:
    """The plugin provenance recorded in a run's manifest.

    Reads the manifest's `environment.plugins` list and its `plugin_owners`
    map; nothing is looked up in the current installation.

    Args:
        manifest: A parsed run manifest, such as
            [`RunEntry.manifest`][fabricgym.runs.RunEntry.manifest], or `None`.

    Returns:
        The recorded packages and namespace owners. `None` when the manifest
        is `None` or predates provenance (it has no `plugin_owners` key); a
        run that recorded provenance but used no plugin data returns empty
        packages and owners, not `None`. A manifest with owners but no
        package list returns the owners with no packages.

    Since: v1.0.0
    """
    if manifest is None or "plugin_owners" not in manifest:
        return None
    environment = manifest.get("environment") or {}
    packages = tuple(
        PluginPackage.model_validate(entry) for entry in environment.get("plugins") or ()
    )
    owners = MappingProxyType(dict(manifest["plugin_owners"] or {}))
    return PluginProvenance(packages=packages, owners=owners)


def installed_plugin_packages() -> tuple[PluginPackage, ...]:
    """The FabricGym plugin packages installed now.

    A plugin package is any installed distribution other than `fabricgym`
    that publishes an entry point in a `fabricgym.*` group. One entry per
    distribution, sorted by name, in the shape a run records them.

    Since: v1.0.0
    """
    return tuple(plugin_packages.installed_plugin_packages())


def installed_namespaces() -> frozenset[str]:
    """The plugin namespaces installed now, including core's own `fabricgym`.

    Every namespace an installed plugin package declares, `fabricgym`, and the
    qualified name (`vendor.name`) of each workload core itself publishes.
    Compare it with
    [`PluginProvenance.owners`][fabricgym.runs.PluginProvenance.owners] through
    [`namespace_installed`][fabricgym.runs.namespace_installed] to find what a
    run used that is no longer installed.

    Reads entry point metadata only; no plugin code is loaded.

    Since: v1.0.0
    """
    declared = namespace_table().namespaces.values()
    return frozenset(declared) | {CORE_PACKAGE} | _core_workloads()


def _core_workloads() -> frozenset[str]:
    names: set[str] = set()
    # The callback workload has no entry point; trials.run registers it by hand.
    registry = WorkloadRegistry()
    register_callback_definition(registry)
    names.update(d.qualified_name for d in registry.all())
    for ep in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
        dist = getattr(ep, "dist", None)
        if dist is not None and canonicalize_name(dist.name) != CORE_PACKAGE:
            continue
        try:
            definition = ep.load()
        except Exception:  # noqa: BLE001 - a broken core entry point is not a namespace
            continue
        if isinstance(definition, WorkloadDefinition):
            names.add(definition.qualified_name)
    return frozenset(names)


def namespace_installed(namespace: str, installed: frozenset[str]) -> bool:
    """Whether `namespace` is, or is inside, an installed namespace.

    True when `namespace` equals a member of `installed` or lies under one at a
    dot boundary: `otg.ccl` is installed when `otg` is, `otgx` is not.

    Args:
        namespace: A plugin namespace or qualified name, such as a key of
            [`PluginProvenance.owners`][fabricgym.runs.PluginProvenance.owners].
        installed: The namespaces installed now, from
            [`installed_namespaces`][fabricgym.runs.installed_namespaces].

    Returns:
        `True` if installed, `False` otherwise.

    Since: v1.0.0
    """
    return any(namespace == n or namespace.startswith(n + ".") for n in installed)
