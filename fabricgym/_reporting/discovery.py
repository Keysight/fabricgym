"""Entry-point discovery for the report-layer registries.

A report, a role and a source all reach their registry the same way: an
installed distribution publishes it under one of three entry-point groups,
and ``discover()`` loads them. Nothing is registered by import side effect,
which is what lets a report be resolved *by id* -- the CLI takes a report id
from the command line and never names a module.

Three groups, one per registry:

- ``fabricgym.reports`` -> ``Report`` -> ``report.default_report_registry``
- ``fabricgym.roles`` -> ``RoleSpec`` -> ``roles.default_role_registry``
- ``fabricgym.sources`` -> ``SourceSpec`` -> ``tables.default_source_registry``

An entry point may resolve to one spec or to a list of them, because both
shapes exist in practice: a report entry point names a single ``Report``
constant, while a role/source pack publishes a ``ROLES``/``SOURCES`` list.

Failure is contained the way the rest of this package contains it. A plugin
whose module fails to import, whose entry point resolves to the wrong type,
or whose name collides with one already registered is logged and skipped;
discovery carries on with the rest. The blast radius of a broken third-party
package must be that package's own elements, never the report -- the same
rule ``roles.resolve_role`` follows for a provider whose adapter raises, and
the same one ``WorkloadRegistry.discover_plugins`` follows for workloads.

Idempotent, and deliberately so: ``check()`` calls it on every run, and the
CLI calls it again before resolving a report id. Re-loading one entry point
yields the *same* module-level constant, so the re-registration is skipped
rather than reported as a collision.

Core lives by this too. ``fabricgym``'s own two reports are published
through ``fabricgym.reports`` in ``pyproject.toml``, not imported here, so
the mechanism a third party depends on is the one core's own reports use.
Core's canonical *sources*, by contrast, are registered by ``tables.py`` at
import: they are not optional, not separately installable, and the registry
they populate is defined in that same module.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from importlib.metadata import entry_points
from typing import Protocol, TypeVar

from fabricgym._reporting.report import (
    Report,
    ReportRegistry,
    UnknownReportError,
    default_report_registry,
)
from fabricgym._reporting.roles import RoleRegistry, RoleSpec, default_role_registry
from fabricgym._reporting.sources import SourceRegistry, SourceSpec
from fabricgym._reporting.tables import default_source_registry
from fabricgym._utils.plugin_namespaces import (
    ProblemSink,
    registration_allowed,
)

logger = logging.getLogger(__name__)

REPORTS_GROUP = "fabricgym.reports"
ROLES_GROUP = "fabricgym.roles"
SOURCES_GROUP = "fabricgym.sources"

__all__ = ["UnknownReportError", "discover", "discover_reports", "load_report", "report_ids"]

T = TypeVar("T")


class _Registry(Protocol[T]):
    """The two methods ``_load`` needs; all three registries provide them.

    Positional-only, so this matches ``ReportRegistry.get(self, id)`` as
    well as ``SourceRegistry.get(self, name)`` -- the parameter names
    differ, the shape does not.
    """

    def register(self, spec: T, /) -> None: ...

    def get(self, name: str, /) -> T: ...


def discover(
    *,
    report_registry: ReportRegistry = default_report_registry,
    role_registry: RoleRegistry = default_role_registry,
    source_registry: SourceRegistry = default_source_registry,
    problems: ProblemSink | None = None,
) -> None:
    """Load every installed report, role and source into its registry.

    Safe to call repeatedly (see the module docstring). The registries are
    parameters so a test can discover into a fresh one instead of the
    process-global default. ``problems`` is told each skipped entry point.
    """
    _load(REPORTS_GROUP, Report, report_registry, lambda report: report.id, problems=problems)
    _load(ROLES_GROUP, RoleSpec, role_registry, lambda spec: spec.name, problems=problems)
    _load(SOURCES_GROUP, SourceSpec, source_registry, lambda spec: spec.name, problems=problems)


def discover_reports(registry: ReportRegistry = default_report_registry) -> ReportRegistry:
    """Load every ``fabricgym.reports`` entry point into `registry` and return it.

    Safe to repeat. An entry point that fails to load, publishes something
    that is not a [Report][fabricgym.reporting.Report], or repeats an id
    already registered is logged and skipped, so one broken plugin never
    costs the others.

    Args:
        registry: The registry to fill. Defaults to the process-wide one that
            [`report_ids`][fabricgym.reporting.report_ids] and
            [`load_report`][fabricgym.reporting.load_report] use.

    Returns:
        `registry`, so ``discover_reports(ReportRegistry())`` reads as a
        constructor.

    Since: v1.0.0
    """
    _load(REPORTS_GROUP, Report, registry, lambda report: report.id)
    return registry


def report_ids(
    *,
    report_registry: ReportRegistry = default_report_registry,
) -> list[str]:
    """Every registered report id, discovering installed packages first.

    The set is installation-specific -- an installed package can publish its
    own report -- so this is the only way to find out what is available.

    Args:
        report_registry: Registry to discover into and list. The default is
            the process-wide one; a test passes a fresh registry to avoid it.

    Returns:
        The ids, sorted.

    Since: v1.0.0
    """
    discover(report_registry=report_registry)
    return report_registry.names()


def load_report(
    report_id: str,
    *,
    report_registry: ReportRegistry = default_report_registry,
) -> Report:
    """The registered report with ``report_id``, discovering first.

    The id-to-report step, as one call: this is what makes a report
    addressable by name from outside the package, which is the whole point
    of publishing reports through an entry-point group rather than
    importing them. ``fabricgym results generate <report-id>`` is this
    function with a CLI in front of it.

    Args:
        report_id: Id of the report, as ``report_ids()`` lists it.
        report_registry: Registry to discover into and read. The default is
            the process-wide one; a test passes a fresh registry to avoid it.

    Raises:
        UnknownReportError: No report has ``report_id``. The message names
            every registered id, since a caller that guessed wrong has
            nowhere else to read the set off.

    Since: v1.0.0
    """
    discover(report_registry=report_registry)
    return report_registry.get(report_id)


def _load(
    group: str,
    kind: type[T],
    registry: _Registry[T],
    key: Callable[[T], str],
    origins: dict[str, str] | None = None,
    *,
    problems: ProblemSink | None = None,
) -> None:
    """Register everything published under ``group``, skipping what cannot be.

    ``origins``, when given, gains each registered name's distribution.
    ``problems``, when given, is told ``(entry_point, reason)`` for each skip."""
    for entry_point in entry_points(group=group):
        try:
            loaded = entry_point.load()
        except Exception as exc:
            logger.warning(
                "Failed to load %s entry point %r", group, entry_point.name, exc_info=True
            )
            if problems is not None:
                problems(entry_point, f"failed to load: {exc}")
            continue
        for spec in _as_specs(loaded):
            if not isinstance(spec, kind):
                if problems is not None:
                    problems(
                        entry_point, f"published {type(spec).__name__}, expected {kind.__name__}"
                    )
                logger.warning(
                    "%s entry point %r published %s, expected %s -- skipping",
                    group,
                    entry_point.name,
                    type(spec).__name__,
                    kind.__name__,
                )
                continue
            name = key(spec)
            dist = getattr(entry_point, "dist", None)
            package = dist.name if dist else None
            if not registration_allowed(
                package, name, logger, problems=problems, entry_point=entry_point
            ):
                continue
            _register(registry, spec, name, group=group, source=entry_point.name)
            if problems is not None and _registered(registry, name) is not spec:
                problems(entry_point, f"{name!r} is already registered by another entry point")
            if origins is not None and name not in origins and _registered(registry, name) is spec:
                origins[name] = entry_point.dist.name if entry_point.dist else ""


def _register(
    registry: _Registry[T],
    spec: T,
    name: str,
    *,
    group: str,
    source: str,
) -> None:
    """Register ``spec`` unless it is already there, or the name is taken."""
    if _registered(registry, name) is spec:
        # The same entry point re-loaded in this process hands back the same
        # module-level constant. That is re-discovery, not a collision, and
        # is what makes `discover()` idempotent.
        logger.debug("%s %r already registered, skipping re-discovery", group, name)
        return
    try:
        registry.register(spec)
    except ValueError as exc:
        # Two distributions claiming one name. Unlike the authoring
        # conflicts this package raises on, neither party is reachable from
        # here to fix it, and refusing would let any installed package take
        # every report down -- so the first registration stands and the
        # second is reported.
        logger.warning("%s entry point %r: %s", group, source, exc)


def _registered(registry: _Registry[T], name: str) -> T | None:
    """What ``registry`` holds under ``name``, or ``None`` if nothing does.

    Every registry signals "no such name" with its own ``ValueError``
    subclass (``UnknownReportError``/``UnknownRoleError``/
    ``UnknownSourceError``); this asks the question without importing all
    three.
    """
    try:
        return registry.get(name)
    except ValueError:
        return None


def _as_specs(loaded: object) -> Iterable[object]:
    """One entry point's value as the specs it publishes.

    A ``list``/``tuple`` is a pack of specs; anything else is one spec. The
    element type is checked by the caller, so a list of the wrong thing is
    skipped element by element rather than wholesale.
    """
    if isinstance(loaded, (list, tuple)):
        return loaded
    return [loaded]
