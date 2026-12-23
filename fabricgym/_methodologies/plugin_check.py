"""Every way core would refuse or drop one distribution's plugins.

Behind ``fabricgym.testing.plugin_problems``. Each registry group is checked by
running that registry's own discovery into a fresh registry with a ``problems``
sink, so the check is core's discovery and cannot drift from it. Discovery reads
every installed distribution, as it does at run time; only the problems whose
entry point belongs to the distribution asked about are kept.

It lives in ``_methodologies`` because that is the one band that may import every
registry it runs (``_reporting`` is beside it; ``_utils`` is below them all).
"""

from __future__ import annotations

import importlib.metadata
from collections.abc import Callable
from typing import Final

from packaging.utils import canonicalize_name

from fabricgym._config.installation.components import SETUP_GROUP, discover_components
from fabricgym._domain.fabric.templates.registry import ENTRY_POINT_GROUP as TEMPLATES_GROUP
from fabricgym._domain.fabric.templates.registry import TemplateRegistry
from fabricgym._domain.impairments.registry import ENTRY_POINT_GROUP as IMPAIRMENTS_GROUP
from fabricgym._domain.impairments.registry import ImpairmentRegistry
from fabricgym._domain.workloads.registry import ENTRY_POINT_GROUP as WORKLOADS_GROUP
from fabricgym._domain.workloads.registry import WorkloadRegistry
from fabricgym._infrastructure.fabric.nos_registry import ENTRY_POINT_GROUP as NOS_GROUP
from fabricgym._infrastructure.fabric.nos_registry import NosRegistry
from fabricgym._methodologies.registry import METHODOLOGIES_GROUP, MethodologyRegistry
from fabricgym._methodologies.registry import discover as discover_methodologies
from fabricgym._methodologies.site_files import SITE_FILES_GROUP
from fabricgym._reporting import discovery as reporting
from fabricgym._reporting.panels import PANELS_GROUP, PanelRegistry, discover_panels
from fabricgym._reporting.report import ReportRegistry
from fabricgym._reporting.roles import RoleRegistry
from fabricgym._reporting.sources import SourceRegistry
from fabricgym._utils.plugin_namespaces import NAMESPACE_GROUP, ProblemSink, namespace_table

DOCS_GROUP: Final = "fabricgym.docs"
"""Read by the docs site build (``docs-tools``), not by the package itself."""

_DISCOVERIES: Final[tuple[tuple[tuple[str, ...], Callable[[ProblemSink], object]], ...]] = (
    (
        (reporting.REPORTS_GROUP, reporting.ROLES_GROUP, reporting.SOURCES_GROUP),
        lambda problems: reporting.discover(
            report_registry=ReportRegistry(),
            role_registry=RoleRegistry(),
            source_registry=SourceRegistry(),
            problems=problems,
        ),
    ),
    ((PANELS_GROUP,), lambda problems: discover_panels(PanelRegistry(), problems)),
    (
        (METHODOLOGIES_GROUP,),
        lambda problems: discover_methodologies(MethodologyRegistry(), problems),
    ),
    ((WORKLOADS_GROUP,), lambda problems: WorkloadRegistry().discover_plugins(problems)),
    ((IMPAIRMENTS_GROUP,), lambda problems: ImpairmentRegistry().discover_plugins(problems)),
    ((TEMPLATES_GROUP,), lambda problems: TemplateRegistry().discover_plugins(problems)),
    ((NOS_GROUP,), lambda problems: NosRegistry().discover_plugins(problems)),
    ((SETUP_GROUP,), discover_components),
)
"""Each registry discovery, with the groups it reads."""

LOAD_ONLY_GROUPS: Final = frozenset({NAMESPACE_GROUP, SITE_FILES_GROUP, DOCS_GROUP})
"""Groups with no registry: an entry point only has to load."""

CORE_GROUPS: Final = LOAD_ONLY_GROUPS | {g for groups, _ in _DISCOVERIES for g in groups}
"""Every ``fabricgym.*`` entry-point group core reads."""


def plugin_problems(distribution: str) -> list[str]:
    """See ``fabricgym.testing.plugin_problems``."""
    dist = importlib.metadata.distribution(distribution)
    package = dist.name
    key = canonicalize_name(package)
    entry_points = [ep for ep in dist.entry_points if ep.group.startswith("fabricgym.")]
    problems: set[str] = set()

    def collect(entry_point: object, reason: str) -> None:
        ep_dist = getattr(entry_point, "dist", None)
        if ep_dist is not None and canonicalize_name(ep_dist.name) == key:
            problems.add(f"{entry_point.group}:{entry_point.name}: {reason}")  # type: ignore[attr-defined]

    published = {ep.group for ep in entry_points}
    for groups, run in _DISCOVERIES:
        if published.intersection(groups):
            run(collect)

    declaration_refusal = namespace_table().refusals.get(key)
    for ep in entry_points:
        where = f"{ep.group}:{ep.name}"
        if ep.group not in CORE_GROUPS:
            problems.add(f"{where}: core reads no such group")
            continue
        if ep.group not in LOAD_ONLY_GROUPS:
            continue
        if ep.group == NAMESPACE_GROUP and declaration_refusal is not None:
            problems.add(f"{where}: package {package!r} {declaration_refusal}")
        try:
            ep.load()
        except Exception as exc:  # noqa: BLE001 - reporting the failure is the point
            problems.add(f"{where}: failed to load: {exc}")
    return sorted(problems)
