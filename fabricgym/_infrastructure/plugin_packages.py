"""Installed FabricGym plugin packages and the owner of each plugin namespace."""

from __future__ import annotations

import importlib.metadata
from collections.abc import Iterable

from fabricgym._config.installation import reconcile
from fabricgym._domain.schemas_v3 import PluginPackage
from fabricgym._domain.workloads.registry import WorkloadRegistry, default_registry
from fabricgym._utils.plugin_namespaces import CORE_PACKAGE, namespace_table

_GROUP_PREFIX = "fabricgym."


def installed_plugin_packages() -> list[PluginPackage]:
    """Installed distributions, other than core, that publish a ``fabricgym.*`` entry point.

    Sorted by name, one entry per distribution. A distribution that disappears between
    listing and version lookup is skipped.
    """
    names: set[str] = set()
    for dist in importlib.metadata.distributions():
        name = dist.metadata.get("Name")
        if not name or name == CORE_PACKAGE:
            continue
        if any(ep.group.startswith(_GROUP_PREFIX) for ep in dist.entry_points):
            names.add(name)
    table = namespace_table()
    packages = []
    for name in sorted(names):
        try:
            version = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            continue
        packages.append(
            PluginPackage(
                name=name,
                version=version,
                editable=reconcile.editable(name),
                namespace=table.namespace_of(name),
            )
        )
    return packages


def namespace_owners(
    namespaces: Iterable[str], registry: WorkloadRegistry = default_registry
) -> dict[str, str | None]:
    """Map each plugin namespace to the package that owns it, or ``None``.

    A name equal to or under (dot boundary) a declared namespace belongs to the
    declaring package, by canonical name; one whose first dot-segment is
    ``fabricgym`` belongs to core; any other is owned by the distribution that
    registered the workload with that qualified name (core's own vendor-named
    workloads).
    """
    declared = namespace_table().namespaces
    owners: dict[str, str | None] = {}
    for ns in namespaces:
        owner = next(
            (pkg for pkg, d in declared.items() if ns == d or ns.startswith(d + ".")), None
        )
        if owner is None:
            owner = (
                CORE_PACKAGE
                if ns.split(".", 1)[0] == CORE_PACKAGE
                else registry.distribution_of(ns)
            )
        owners[ns] = owner
    return owners
