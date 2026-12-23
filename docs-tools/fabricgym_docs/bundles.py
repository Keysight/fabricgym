"""A plugin's packaged docs, and whether a public build may include it.

The bundle is a package directory of md2html pages read through
importlib.resources, so a plugin imports nothing from FabricGym to ship
docs. Its index.md front matter says public: true or public: false. The
gate fails closed: a distribution contributing to any seam without
public: true is refused by a public build, whether it said false or
nothing at all. FabricGym itself is the project and needs no declaration.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from importlib.resources import files
from typing import Any

from .collect_catalog import Catalog, DistCatalog

_KEY_LINE = re.compile(r"^([A-Za-z0-9_-]+):( (.*))?$")
CORE = "fabricgym"


@dataclass
class Bundle:
    dist: str
    public: bool | None
    pages: dict[str, str] = field(default_factory=dict)
    assets: dict[str, bytes] = field(default_factory=dict)


def _front_matter(text: str) -> tuple[dict[str, str], list[str]]:
    """Strict front matter: the opener on line 1, a closing line of exactly ``---``,
    only unindented ``key: value`` lines, and no repeated ``public``."""
    lines = text.split("\n")
    if lines[0].rstrip("\r") != "---":
        if lines[0].lstrip("\ufeff").rstrip("\r") == "---":
            return {}, ["its front matter opener is preceded by a byte-order mark"]
        return {}, []
    end = next((i for i, ln in enumerate(lines[1:], 1) if ln.rstrip("\r") == "---"), None)
    if end is None:
        return {}, ["its front matter is never closed with a line of exactly ---"]
    out: dict[str, str] = {}
    errors: list[str] = []
    for line in lines[1:end]:
        if not line or line[0].isspace() or line.startswith("#"):
            continue
        m = _KEY_LINE.match(line.rstrip("\r"))
        if m is None:
            errors.append(f"its front matter has a line that is not `key: value`: {line!r}")
            continue
        key, value = m.group(1), (m.group(3) or "").strip()
        if key in out and key == "public":
            errors.append("its front matter says public more than once")
        out[key] = value
    return out, errors


def _walk(root: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
    for entry in sorted(root.iterdir(), key=lambda e: e.name):
        rel = f"{prefix}{entry.name}"
        if entry.is_dir():
            if entry.name != "__pycache__":
                yield from _walk(entry, rel + "/")
        else:
            yield rel, entry


def read_bundle(dist: DistCatalog) -> tuple[Bundle | None, list[str]]:
    if dist.bundle_module is None:
        return None, []
    name = getattr(dist.bundle_module, "__name__", None)
    if not name or not hasattr(dist.bundle_module, "__path__"):
        return None, [
            f"{dist.name}: its fabricgym.docs entry point must name a package, "
            f"not {dist.bundle_module!r}"
        ]
    root = files(name)
    bundle = Bundle(dist.name, None)
    for rel, entry in _walk(root):
        # Case-insensitive: a page named Notes.MD must be leak-scanned too.
        if rel.lower().endswith(".md"):
            text = entry.read_text()
            # A bundle's own site shell serves only a standalone build; in this
            # one core's shell wraps every page.
            if _front_matter(text)[0].get("site") == "true":
                continue
            bundle.pages[rel] = text
        elif not rel.endswith((".py", ".pyc")):
            bundle.assets[rel] = entry.read_bytes()
    if "index.md" not in bundle.pages:
        return None, [f"{dist.name}: its docs bundle {name} has no index.md"]
    fields, problems = _front_matter(bundle.pages["index.md"])
    errors = [f"{dist.name}: its docs bundle's index.md: {p}" for p in problems]
    value = fields.get("public")
    # Only a real YAML boolean counts; "yes", "True", "1" and quoted strings do not.
    if problems:
        bundle.public = None
    else:
        bundle.public = {"true": True, "false": False}.get(value or "")
        if value not in ("true", "false", None):
            errors.append(
                f"{dist.name}: its docs bundle's index.md says public: {value}; write true or false"
            )
    return bundle, errors


def public_gate(catalog: Catalog, bundles: dict[str, Bundle]) -> list[str]:
    errors = []
    for dist in catalog.dists.values():
        if dist.name == CORE:
            continue
        bundle = bundles.get(dist.name)
        if bundle is None or bundle.public is not True:
            errors.append(
                f"{dist.name} contributes to FabricGym but its docs bundle's index.md does "
                "not say public: true; a public build cannot include it"
            )
    return errors


def non_public(catalog: Catalog, bundles: dict[str, Bundle]) -> list[str]:
    return sorted(
        d.name
        for d in catalog.dists.values()
        if d.name != CORE and (bundles.get(d.name) is None or bundles[d.name].public is not True)
    )


def banner(names: list[str]) -> str:
    return (
        "> [!WARNING]\n> **Internal build.** These docs include packages that are not public: "
        f"{', '.join(names)}. Do not share this site outside the team.\n"
    )
