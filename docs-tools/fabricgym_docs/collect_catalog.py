"""What each installed distribution contributes, through every seam.

The registries record what is registered, not who registered it, so this
walks the entry points itself, normalising each value the way the group's
loader does. A plugin that fails to load or publishes the wrong type is an
error naming the distribution: missing docs for an installed plugin would
mislead a reader, so nothing is skipped quietly.
"""

from __future__ import annotations

import importlib
from collections import defaultdict
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from typing import Any

from .seams import SEAMS


@dataclass(frozen=True)
class CallableHook:
    """A callable-shaped seam's entry point: its name and the object it names."""

    name: str
    target: str


@dataclass
class DistCatalog:
    name: str
    version: str
    summary: str
    contributions: dict[str, list[Any]] = field(default_factory=lambda: defaultdict(list))
    bundle_module: Any | None = None


@dataclass
class Catalog:
    dists: dict[str, DistCatalog]
    errors: list[str]


def _type(qualname: str) -> type:
    module, name = qualname.rsplit(".", 1)
    found: type = getattr(importlib.import_module(module), name)
    return found


def collect_catalog() -> Catalog:
    dists: dict[str, DistCatalog] = {}
    errors: list[str] = []
    for group, seam in SEAMS.items():
        for ep in sorted(
            entry_points(group=group), key=lambda e: (e.dist.name if e.dist else "", e.name)
        ):
            if ep.dist is None:
                errors.append(f"{group} entry point {ep.name!r} belongs to no distribution")
                continue
            dist = ep.dist
            dc = dists.setdefault(
                dist.name, DistCatalog(dist.name, dist.version, dist.metadata.get("Summary") or "")
            )
            try:
                loaded = ep.load()
            except Exception as exc:
                errors.append(f"{dist.name}: {group} entry point {ep.name!r} failed to load: {exc}")
                continue
            if seam.shape == "callable":
                if not callable(loaded):
                    errors.append(
                        f"{dist.name}: {group} entry point {ep.name!r} published "
                        f"{type(loaded).__name__}, which is not callable"
                    )
                    continue
                dc.contributions[group].append(CallableHook(ep.name, ep.value))
                continue
            if seam.shape == "module" or seam.expects is None:
                dc.bundle_module = loaded
                continue
            kind = _type(seam.expects)
            values = (
                list(loaded)
                if seam.shape == "many" and isinstance(loaded, (list, tuple))
                else [loaded]
            )
            for v in values:
                if not isinstance(v, kind):
                    errors.append(
                        f"{dist.name}: {group} entry point {ep.name!r} published "
                        f"{type(v).__name__}, not {kind.__name__}"
                    )
                    continue
                dc.contributions[group].append(v)
    return Catalog(dict(sorted(dists.items())), errors)
