"""The lab layout: the single source of every lab path pattern.

A lab is a directory tree under ``fabric/``. This module names the kinds of
file that live in it, where each kind lives, how its path is built from name
parts, and how a relative path is classified back into a kind plus parts.
The installation description that calling tools read is generated from
here, so a new file kind or path shape is added in this module only.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from types import MappingProxyType
from typing import Final, Literal

FABRIC_SUBDIR: Final = "fabric"

#: Directories a lab creates for itself (the others are library-only).
LAB_CREATE_DIRS: Final[tuple[str, ...]] = (
    "specs",
    "sites",
    "credentials",
    "profiles",
    "configs",
    "bound",
    "deployed",
)

#: The site name a bound file carries when it has none in its filename.
LOCAL_SITE: Final = "local"

#: A name part: no separator, no dot, no leading ``-`` (it would read as an
#: option when passed to argv).
PART_PATTERN: Final = r"[^/@.\-][^/@.]*"

_PLACEHOLDER = re.compile(r"\{(\w+)\}")


@lru_cache(maxsize=None)
def _compile(template: str) -> re.Pattern[str]:
    out: list[str] = []
    pos = 0
    for m in _PLACEHOLDER.finditer(template):
        out.append(re.escape(template[pos : m.start()]))
        out.append(f"(?P<{m.group(1)}>{PART_PATTERN})")
        pos = m.end()
    out.append(re.escape(template[pos:]))
    return re.compile("".join(out))


@dataclass(frozen=True)
class PathPattern:
    """A relative path template such as ``bound/{fabric}@{site}.yaml``."""

    template: str
    defaults: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Read-only, so a module-level constant cannot be mutated.
        object.__setattr__(self, "defaults", MappingProxyType(dict(self.defaults)))

    @property
    def parts(self) -> tuple[str, ...]:
        return tuple(_PLACEHOLDER.findall(self.template))

    def match(self, rel: str) -> dict[str, str] | None:
        """Return the name parts of ``rel`` (plus defaults), or None."""
        m = _compile(self.template).fullmatch(rel)
        if m is None:
            return None
        return {**self.defaults, **m.groupdict()}

    def format(self, **parts: str) -> str:
        """Build the relative path from name parts."""
        missing = [p for p in self.parts if p not in parts]
        if missing:
            raise KeyError(f"{self.template}: missing part(s) {', '.join(missing)}")
        return self.template.format(**{p: parts[p] for p in self.parts})

    def accepts(self, parts: Mapping[str, str]) -> bool:
        """True if ``format(**parts)`` reproduces these parts on ``match``."""
        needed = set(self.parts)
        if not needed <= set(parts):
            return False
        return all(
            parts.get(k, v) == v for k, v in self.defaults.items() if k not in needed
        ) and set(parts) <= needed | set(self.defaults)


@dataclass(frozen=True)
class FileKind:
    kind: str
    dir: str
    patterns: tuple[PathPattern, ...]
    schema: str | None
    origin: Literal["authored", "generated"]
    #: Shared setup: a file a lab may keep in the workspace for every lab to use
    #: (credentials, profiles, platforms, config templates). A pipeline's own files
    #: (specs, sites, bindings, inventories and what is built from them) belong in a lab.
    shared: bool = False

    def path(self, **parts: str) -> str:
        """Build the relative path, preferring a pattern that elides defaults."""
        ordered = sorted(self.patterns, key=lambda p: not p.defaults)
        for pat in ordered:
            if pat.accepts(parts):
                return pat.format(**parts)
        raise KeyError(f"{self.kind}: no pattern takes parts {sorted(parts)}")


def _kind(
    kind: str,
    dir: str,
    templates: tuple[PathPattern, ...] | str,
    schema: str | None,
    origin: Literal["authored", "generated"] = "authored",
    *,
    shared: bool = False,
) -> FileKind:
    if isinstance(templates, str):
        templates = (PathPattern(templates),)
    return FileKind(kind, dir, templates, schema, origin, shared)


_S = "fabric/schemas/{}.json"

#: Patterns never overlap: a name part excludes ``/``, ``@`` and ``.``, so no
#: path matches two (kind, pattern) pairs (tested by ``test_patterns_never_overlap``).
#: The order is only a stable listing order.
KINDS: Final[tuple[FileKind, ...]] = (
    _kind(
        "site-discovered",
        "sites",
        "sites/{site}.discovered.yaml",
        _S.format("site_discovered"),
        "generated",
    ),
    # The library's shipped examples are specs and sites too: core resolves a name across
    # `specs/` and `examples/`, and a site across `sites/` and `examples/sites/`
    # (fabric-model.md#hierarchy), so the description lists both, and a tool pairs a bound
    # file built from an example with the example. The first pattern is where a kind is
    # written (`fabric init`); nothing writes under `examples/`.
    _kind(
        "site",
        "sites",
        (PathPattern("sites/{site}.yaml"), PathPattern("examples/sites/{site}.yaml")),
        _S.format("site"),
    ),
    _kind(
        "fabric-spec",
        "specs",
        (PathPattern("specs/{fabric}.yaml"), PathPattern("examples/{fabric}.yaml")),
        _S.format("fabric"),
    ),
    _kind(
        "bound-topology",
        "bound",
        (
            PathPattern("bound/{fabric}@{site}.yaml"),
            PathPattern("bound/{fabric}.yaml", defaults={"site": LOCAL_SITE}),
        ),
        _S.format("bound_topology"),
        "generated",
    ),
    _kind(
        "deployed-topology",
        "deployed",
        (
            PathPattern("deployed/{fabric}@{site}.yaml"),
            PathPattern("deployed/{fabric}.yaml", defaults={"site": LOCAL_SITE}),
        ),
        _S.format("deployed_topology"),
        "generated",
    ),
    _kind(
        "credentials",
        "credentials",
        "credentials/{name}.yaml",
        _S.format("credentials"),
        shared=True,
    ),
    _kind("profile", "profiles", "profiles/{name}.yaml", _S.format("profile"), shared=True),
    _kind("platform", "platforms", "platforms/{name}.yaml", _S.format("platform"), shared=True),
    _kind("config-template", "configs", "configs/{name}.conf.tmpl", None, shared=True),
    _kind("binding", "bindings", "bindings/{name}.yaml", _S.format("binding")),
    _kind(
        "physical-inventory",
        "inventories",
        "inventories/{name}.yaml",
        _S.format("physical_inventory"),
    ),
)

_BY_KIND: Final[dict[str, FileKind]] = {k.kind: k for k in KINDS}


def kind_named(kind: str) -> FileKind:
    """Look a kind up by its name (``KeyError`` if unknown)."""
    return _BY_KIND[kind]


def classify(rel: str) -> tuple[FileKind, dict[str, str]] | None:
    """Classify a lab-relative path into its kind and name parts.

    At most one pattern can match (see ``KINDS``), so the scan order is moot."""
    for kind in KINDS:
        for pattern in kind.patterns:
            parts = pattern.match(rel)
            if parts is not None:
                return kind, parts
    return None


def bound_label(fabric: str, site: str) -> str:
    """The stem of a bound file: ``fabric`` for the local site, else ``fabric@site``."""
    return fabric if site == LOCAL_SITE else f"{fabric}@{site}"


def parse_bound_label(stem: str) -> tuple[str, str]:
    """Inverse of :func:`bound_label`; ``ValueError`` if no bound pattern takes ``stem``."""
    rel = f"{_BY_KIND['bound-topology'].dir}/{stem}.yaml"
    for pattern in _BY_KIND["bound-topology"].patterns:
        parts = pattern.match(rel)
        if parts is not None:
            return parts["fabric"], parts["site"]
    raise ValueError(f"not a bound label: {stem!r}")
