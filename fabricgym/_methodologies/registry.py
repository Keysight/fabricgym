"""Installed methodologies, from the ``fabricgym.methodologies`` entry-point group."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from fabricgym._methodologies.values import Methodology
from fabricgym._reporting import discovery
from fabricgym._reporting.discovery import _as_specs, _load
from fabricgym._utils.plugin_namespaces import ProblemSink

METHODOLOGIES_GROUP = "fabricgym.methodologies"


class UnknownMethodologyError(ValueError):
    """No methodology with that id is installed; the message names the installed ids.

    Since: v1.0.0
    """


class MethodologyRegistry:
    """The installed methodologies by id.

    Start empty, then fill with
    [`discover_methodologies`][fabricgym.methodologies.discover_methodologies].

    Since: v1.0.0
    """

    def __init__(self) -> None:
        self._methodologies: dict[str, Methodology] = {}
        self.origins: dict[str, str] = {}
        """Methodology id -> the distribution that published it, for what discovery loaded."""

    def register(self, methodology: Methodology, /) -> None:
        """Add a methodology; raises ``ValueError`` if its id is already registered."""
        if methodology.id in self._methodologies:
            raise ValueError(f"methodology {methodology.id!r} is already registered")
        self._methodologies[methodology.id] = methodology

    def get(self, id: str, /) -> Methodology:  # noqa: A002
        """The methodology with that id; raises `UnknownMethodologyError` if there is none."""
        try:
            return self._methodologies[id]
        except KeyError:
            raise UnknownMethodologyError(
                f"no methodology {id!r}; installed: {', '.join(self.names()) or 'none'}"
            ) from None

    def names(self) -> list[str]:
        """The registered ids, sorted."""
        return sorted(self._methodologies)

    def all(self) -> list[Methodology]:
        """The registered methodologies, in id order."""
        return [self._methodologies[n] for n in self.names()]


default_methodology_registry = MethodologyRegistry()


def discover(
    registry: MethodologyRegistry = default_methodology_registry,
    problems: ProblemSink | None = None,
) -> None:
    _load(
        METHODOLOGIES_GROUP,
        Methodology,
        registry,
        lambda e: e.id,
        registry.origins,
        problems=problems,
    )


def discover_methodologies(
    registry: MethodologyRegistry = default_methodology_registry,
) -> MethodologyRegistry:
    """Load every ``fabricgym.methodologies`` entry point into `registry` and return it.

    Safe to repeat. An entry point that fails to load, or publishes something
    that is not a [Methodology][], is logged and skipped; when two packages
    publish one id, the first registered stands.

    Args:
        registry: The registry to fill. Defaults to the process-wide one the
            ``fabricgym experiment`` commands use.

    Returns:
        `registry`, for chaining into
        [`group_experiments`][fabricgym.methodologies.group_experiments].

    Since: v1.0.0
    """
    discover(registry)
    return registry


def load_methodology(
    id: str, registry: MethodologyRegistry = default_methodology_registry
) -> Methodology:  # noqa: A002
    """The registered methodology with an id, discovering first; raises `UnknownMethodologyError` naming the installed ids.

    Discovery loads every `fabricgym.methodologies` entry point into `registry`.
    It is safe to repeat: re-loading the same value is not a collision. An
    entry point that fails to load, or publishes something that is not an
    [Methodology][], is logged and skipped; when two packages publish one id,
    the first registered stands and the second is logged.

    Args:
        id: The methodology id, as an experiment record's `methodology` names it.
        registry: The registry to discover into and look in; the default is
            the process-wide one.

    Returns:
        The methodology.

    Raises:
        UnknownMethodologyError: No installed methodology has that id.

    Since: v1.0.0
    """
    discover(registry)
    return registry.get(id)


def methodology_ids(registry: MethodologyRegistry = default_methodology_registry) -> list[str]:
    """Every registered methodology id, discovering installed packages first.

    Discovery is as in [load_methodology][]: entry points that fail to load are
    logged and left out rather than raised.

    Args:
        registry: The registry to discover into and list; the default is the
            process-wide one.

    Returns:
        The ids, sorted.

    Since: v1.0.0
    """
    discover(registry)
    return registry.names()


def methodology_source(
    id: str,  # noqa: A002
    registry: MethodologyRegistry = default_methodology_registry,
) -> Path | None:
    """The source file of the module whose entry point published a registered methodology.

    That is where the methodology and its presets are written, for a reader
    who wants to see or change them. Nothing is discovered: ask after
    discovery, as [load_methodology][] does.

    Args:
        id: The methodology id.
        registry: The registry the methodology is registered in.

    Returns:
        The file, or `None` when no ``fabricgym.methodologies`` entry point
        publishes this methodology (one registered by hand) or its module has
        no file.

    Raises:
        UnknownMethodologyError: No methodology with that id is registered.

    Since: v1.0.0
    """
    methodology = registry.get(id)
    for entry_point in discovery.entry_points(group=METHODOLOGIES_GROUP):
        try:
            loaded = entry_point.load()
        except Exception:  # noqa: BLE001 - discovery already logged it; it published nothing
            continue
        if not any(spec is methodology for spec in _as_specs(loaded)):
            continue
        spec = importlib.util.find_spec(entry_point.module)
        return Path(spec.origin) if spec and spec.origin else None
    return None
