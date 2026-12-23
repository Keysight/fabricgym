"""The namespace each plugin package declares, and the check that an id stays inside it."""

from __future__ import annotations

import functools
import importlib.metadata
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from packaging.utils import canonicalize_name

NAMESPACE_GROUP: Final = "fabricgym.namespace"
CORE_PACKAGE: Final = "fabricgym"

ProblemSink = Callable[[Any, str], None]
"""Told ``(entry_point, reason)`` for each entry point a discovery refuses or drops.

Every registry's discovery takes one as ``problems``; ``testing.plugin_problems``
collects through it. ``Any`` because tests pass stand-in entry points."""

_NAMESPACE_RE: Final = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*")


def _declarations() -> list[tuple[str, str]]:
    """``(package, namespace)`` for every namespace entry point of every installed distribution.

    Reads metadata only; the entry point name is the namespace and nothing is imported.
    """
    found: list[tuple[str, str]] = []
    for dist in importlib.metadata.distributions():
        try:
            package = dist.metadata.get("Name")
            if not package:
                continue
            found.extend(
                (package, ep.name) for ep in dist.entry_points if ep.group == NAMESPACE_GROUP
            )
        except Exception:  # noqa: BLE001 - a broken distribution must not break discovery
            continue
    return found


def _overlaps(a: str, b: str) -> bool:
    return a == b or a.startswith(b + ".") or b.startswith(a + ".")


def _invalid_reason(namespace: str) -> str | None:
    if not _NAMESPACE_RE.fullmatch(namespace):
        return (
            f"declares malformed namespace {namespace!r} "
            "(dot-separated segments of lowercase letters, digits and underscores)"
        )
    if namespace == CORE_PACKAGE or namespace.startswith(CORE_PACKAGE + "."):
        return f"declares namespace {namespace!r}, which is reserved for FabricGym itself"
    return None


@dataclass(frozen=True)
class NamespaceTable:
    """Accepted namespaces by canonical package name, and the reason for each refusal."""

    namespaces: Mapping[str, str] = field(default_factory=dict)
    refusals: Mapping[str, str] = field(default_factory=dict)

    def namespace_of(self, package: str | None) -> str | None:
        """The namespace ``package`` may register in; core owns ``fabricgym``."""
        if package is None:
            return None
        key = canonicalize_name(package)
        if key == CORE_PACKAGE:
            return CORE_PACKAGE
        return self.namespaces.get(key)

    def check(self, package: str | None, name: str) -> str | None:
        """``None`` when ``package`` may register ``name``, otherwise the reason it may not."""
        if package is None:
            return None
        key = canonicalize_name(package)
        if key == CORE_PACKAGE:
            return None
        namespace = self.namespaces.get(key)
        if namespace is not None:
            if name == namespace or name.startswith(namespace + "."):
                return None
            return (
                f"package {package!r} owns namespace {namespace!r}, so it may not register {name!r}"
            )
        if key in self.refusals:
            return (
                f"package {package!r} may not register {name!r}: its namespace declaration "
                f"is refused because it {self.refusals[key]}"
            )
        return f"package {package!r} declares no namespace, so it may not register {name!r}"


def _build(declarations: list[tuple[str, str]]) -> NamespaceTable:
    # One distribution can be listed twice (two sys.path entries); identical pairs are one.
    by_package: dict[str, list[str]] = {}
    for canon, namespace in dict.fromkeys(
        (canonicalize_name(package), namespace) for package, namespace in declarations
    ):
        if canon != CORE_PACKAGE:
            by_package.setdefault(canon, []).append(namespace)

    refusals: dict[str, str] = {}
    candidates: dict[str, str] = {}
    for key, declared in by_package.items():
        if len(declared) > 1:
            names = ", ".join(repr(n) for n in sorted(declared))
            refusals[key] = f"declares more than one namespace ({names})"
        elif (reason := _invalid_reason(declared[0])) is not None:
            refusals[key] = reason
        else:
            candidates[key] = declared[0]

    for key, namespace in candidates.items():
        clashes = sorted(
            other for other, ns in candidates.items() if other != key and _overlaps(namespace, ns)
        )
        if clashes:
            refusals[key] = (
                f"declares namespace {namespace!r}, which overlaps the namespace of "
                + ", ".join(f"{other!r} ({candidates[other]!r})" for other in clashes)
            )
    accepted = {k: ns for k, ns in candidates.items() if k not in refusals}
    return NamespaceTable(namespaces=accepted, refusals=refusals)


@functools.cache
def namespace_table() -> NamespaceTable:
    """The table for the installed distributions, built once per process."""
    return _build(_declarations())


_recorded: dict[str, list[str]] = {}


def record_refusal(package: str, reason: str) -> None:
    """Remember that discovery refused something from ``package``; repeats are kept once."""
    reasons = _recorded.setdefault(canonicalize_name(package), [])
    if reason not in reasons:
        reasons.append(reason)


def namespace_refusals() -> dict[str, list[str]]:
    """Canonical package to every reason discovery refused it in this process.

    Declaration refusals from the table come first, then refused registrations.
    """
    out = {
        package: [f"package {package!r} {reason}"]
        for package, reason in namespace_table().refusals.items()
    }
    for package, reasons in _recorded.items():
        out.setdefault(package, []).extend(reasons)
    return out


def registration_allowed(
    package: str | None,
    name: str,
    log: logging.Logger,
    *,
    problems: ProblemSink | None = None,
    entry_point: object = None,
) -> bool:
    """Whether ``package`` may register ``name``; a refusal is logged once and recorded.

    ``package`` is ``None`` for an entry point with no distribution, which is trusted.
    ``problems``, when given, is told ``(entry_point, reason)`` on every refusal.
    """
    reason = namespace_table().check(package, name)
    if reason is None:
        return True
    if problems is not None:
        problems(entry_point, reason)
    assert package is not None  # None is always allowed
    key = canonicalize_name(package)
    if reason not in _recorded.get(key, []):
        log.error("refused registration: %s", reason)
        record_refusal(package, reason)
    return False


def reset_namespace_table() -> None:
    """Forget the cached table and recorded refusals (tests)."""
    namespace_table.cache_clear()
    _recorded.clear()
