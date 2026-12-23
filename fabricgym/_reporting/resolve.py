"""Resolution and ``check()``: what a report can validly say about a run set.

``check(report, runs)`` answers one question — can this report be generated
over these runs, and if only partly, which elements degrade and why — and it
answers it without constructing a single figure. It is honestly *not* a
cheap metadata pass: because availability and conformance are judged over
*built* source frames, and a role's adapter plus schema validation have to
run before "the provider drifted" can be told apart from "there was no
provider", ``check()`` is approximately ``generate()`` minus figure
construction and HTML emission. The one guaranteed saving beyond rendering
is real and is the reason evaluation is ordered: report-scoped requirements
whose ``kind`` is ``"run"`` read only the manifest, so they are evaluated
first and can refuse before any builder is called.

Five ideas carry the module:

**A requirement can come from the source, not only the report.** A
provider knows things about its own table a report cannot state without
naming the vendor — whether a chassis armed the latency instrumentation
it is reporting on, say. So ``SourceSpec.requirements`` travels with the
source and reaches the elements bound to it, scoped to the columns each
of them actually reads (see ``_attach_source_requirements``).

**Three classifications, kept apart.** A satisfied element renders
(``"render"``); an unmet one renders its reason and *is* a gap
(``"unmet"``); a finding renders a stated result and is emphatically *not*
a gap (``"finding"``). The motivating case is a fabric whose queues never
crossed the congestion noise floor: ``build_queue_watermarks`` returns
``None`` precisely when that best-possible outcome holds, so availability
is unmet *because* the interesting thing happened. That is why a finding
takes precedence over an unmet within one element: the element has one
slot, and the finding is the truer statement about it.

**Scope decides how many statuses an element gets.** Report scope is
special — an unmet report-scoped requirement is a refusal, not an element
status, since there is nothing left to render. Section and chart scope
produce one status per element, combining the run set through the
requirement's ``quantifier``. ``per_run`` scope, and any chart inside a
``per_fabric`` section, produce one status per (element, run): a per-fabric
section renders one item per fabric, so a single-tier run's item must
degrade without touching its multi-tier neighbour's.

**A raising builder is data, not an escape.** A builder that raises -- a
plugin source refusing a run whose stored values it cannot interpret, say
-- is wrapped in ``SourceBuildError`` and classified as a report-scoped
refusal naming the source, so it becomes visible from ``check()`` instead
of erupting from inside a table builder halfway through rendering.

**Registry questions degrade; authoring conflicts raise.** A binding no
installed source or role provides leaves the elements bound to it unmet
with their own placeholder text, because a stale name in one chart must not
cost a report every other chart. Two sources claiming one role is a
different kind of problem with no safe default, and ``roles.resolve_role``
raises ``AmbiguousRoleError`` for it; ``check()`` deliberately lets that
through rather than dressing a misconfigured installation up as a data gap.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

import pandas as pd
import structlog

from fabricgym._domain.visualization import ChartSpec, ExpandableTableSpec
from fabricgym._reporting._common import dedupe_topology_names
from fabricgym._reporting.criteria import (
    CriterionResult,
    FromRole,
    Value,
    evaluate_criteria,
)
from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.derive import referenced_columns_by_binding
from fabricgym._reporting.discovery import discover
from fabricgym._reporting.report import Report, WorkloadSlot, derive_requirements
from fabricgym._reporting.requirements import Outcome, Quantifier, Requirement
from fabricgym._reporting.roles import (
    AmbiguousRoleError,
    RoleRegistry,
    RoleResolution,
    UnknownRoleError,
    default_role_registry,
    resolve_role,
)
from fabricgym._reporting.schema import SchemaViolation, validate_frame
from fabricgym._reporting.sources import (
    Builder,
    Need,
    NeedingBuilder,
    RunSetBuilder,
    SourceRegistry,
    SourceSpec,
    UnknownSourceError,
)
from fabricgym._reporting.tables import default_source_registry

logger = structlog.get_logger(__name__)

CORE_NAMESPACE = "fabricgym"
"""The publisher prefix core's own sources register under.

Every source named ``fabricgym.<slug>`` is eligible for any run, because
core's registry holds only what is derivable from a run without a provider.
"""

BindingKind = Literal["auto", "role", "source"]
"""Which registry a binding name is meant for.

A chart says this explicitly (``role=`` versus ``source=``/``source_key=``),
and a criterion says it by type (``FromRole`` versus ``FromSource``), so
those call sites pass ``"role"`` or ``"source"``. ``"auto"`` is for a name
arriving with no such declaration — an author-declared report- or
section-scoped requirement's ``binding`` — and consults the role registry
first, since a role is the portable binding and the design's default
choice.
"""

ElementState = Literal["render", "finding", "unmet"]

# How diagnostic one unmet outcome is, lowest first. An element has a single
# rendered slot, so when several of its requirements are unmet only one
# message can occupy it -- and picking by emission order would bury the most
# informative reason. `derive_requirements` emits `source_available` first,
# so emission order reports a provider whose adapter *crashed* as the
# chart's bland "Data not available." placeholder, discarding the one
# distinction the `"resolution"` kind exists to carry.
#
# Parity is unaffected: a genuinely absent source still lands on
# ADAPTER_ABSENT and still renders its placeholder, which is what the ported
# report does. Adapter errors have no parity baseline -- adapters are new in
# this design -- so surfacing them costs nothing.
_RANK_ADAPTER_ERROR = 0
_RANK_SCHEMA_VIOLATION = 1
_RANK_PREDICATE = 2
_RANK_MISSING_COLUMNS = 3
_RANK_NO_FRAME = 4

# The rank is read off the *resolved state*, never off which factory
# produced the requirement -- that distinction is what keeps parity. When a
# source is genuinely absent, `columns_present` and `schema_conforms` both
# come back unmet through their `unknown` policy ("no frame to check
# column(s) against", "no data to check conformance against"), and those
# messages carry strictly less information than the chart's own
# placeholder. Ranking them by factory would let them outrank it and the
# chart would stop rendering the text the ported report renders. They all
# tie at _RANK_NO_FRAME instead, and `sorted` is stable, so the
# first-emitted requirement wins the tie -- `derive_requirements` emits
# `source_available` first, so the placeholder is what shows.


class SourceBuildError(RuntimeError):
    """A source builder raised while building one run's frame.

    Carries the source name and run label alongside the original exception
    so a caller can classify it (``check()`` turns it into a report-scoped
    refusal) instead of having a vendor-specific error surface from inside
    an unrelated table builder.
    """

    def __init__(self, source: str, run: str, original: BaseException) -> None:
        self.source = source
        self.run = run
        self.original = original
        super().__init__(f"source {source!r} failed to build for run {run!r}: {original}")


@dataclass(frozen=True)
class StoredRun:
    """One stored run, as report input.

    ``label`` is what every element status and criterion verdict names, and
    it reads through ``RunDataLoader.topology_name()`` rather than being
    frozen at construction so the existing same-fabric disambiguation
    (``_common.dedupe_topology_names``, which sets the loader's display-name
    override) is reflected here too.

    Since: v1.0.0
    """

    loader: RunDataLoader
    """Reads the run's manifest and artifacts from its stored directory."""
    label_override: str | None = None
    """The name every status and verdict uses for this run, in place of the
    fabric's topology name; ``None`` uses the topology name, disambiguated
    when two runs share one."""

    @classmethod
    def from_dir(cls, path: Path | str, *, label: str | None = None) -> StoredRun:
        """Wrap the run directory at ``path`` — the v1 constructor."""
        return cls(loader=RunDataLoader(Path(path)), label_override=label)

    @classmethod
    def from_result(cls, result: Any) -> StoredRun:
        """Not implemented: an in-process result needs a stored run directory.

        A ``TrialRunResult`` with the default ``storage=None`` has neither a
        run directory nor a manifest, and every artifact path in
        ``RunDataLoader`` resolves against ``run_path`` — so there is
        nothing here to half-support. Accepting unstored results needs a
        ``StoredRun`` protocol (manifest mapping, timeseries frame, artifact
        resolver) and a loader refactor behind it, which is deferred by
        design rather than missing by accident.
        """
        raise NotImplementedError(
            "StoredRun.from_result is not implemented: a report needs a stored run "
            "directory and manifest, which a result with storage disabled has "
            "neither of. Enable storage for the run and use StoredRun.from_dir(path)."
        )

    @property
    def label(self) -> str:
        return self.label_override or self.loader.topology_name()

    @property
    def manifest(self) -> dict:
        return self.loader.manifest()


@dataclass(frozen=True)
class ElementStatus:
    """How one report element fared, optionally for one run.

    ``run`` is ``None`` when the element was classified once over the whole
    run set, and a run label when it was classified per run (``per_run``
    scope, or any chart in a ``per_fabric`` section). ``status`` is
    deliberately *not* the requirement vocabulary: a satisfied requirement
    means the element renders.

    ``message`` is the single string the element's one slot renders.
    ``unmet_messages`` holds *every* unmet reason, ordered most diagnostic
    first, so picking one for the slot throws nothing away — a chart bound
    to a provider whose adapter crashed reports the crash in ``message``
    and still carries the availability and column reasons for anyone
    diagnosing it. Empty whenever ``status`` is ``"render"``; when
    ``status`` is ``"unmet"``, ``message == unmet_messages[0]``.
    """

    key: str
    run: str | None
    status: ElementState
    message: str = ""
    unmet_messages: tuple[str, ...] = ()


@dataclass(frozen=True)
class Compatibility:
    """Everything ``check()`` concluded, with nothing rendered.

    ``refusals`` non-empty means the report cannot be generated over these
    runs at all. ``elements`` carries one status per classified element (or
    per element and run); ``criteria`` carries the acceptance verdicts.

    Since: v1.0.0
    """

    refusals: list[str]
    """Why the report cannot be generated over these runs, one sentence each;
    ``[]`` when it can."""
    elements: list[ElementStatus]
    """How each section and chart fared: one status per element, or per
    element and run where it is judged per run, plus any report-scoped
    findings. Empty when ``check()`` refused before classifying."""
    criteria: list[CriterionResult]
    """The acceptance criteria's verdicts. Empty when ``check()`` refused
    before evaluating them."""

    @property
    def unmet(self) -> list[ElementStatus]:
        """The gaps — findings are results, and are excluded on purpose."""
        return [e for e in self.elements if e.status == "unmet"]

    @property
    def findings(self) -> list[ElementStatus]:
        """Stated results that render in an element's place, not gaps."""
        return [e for e in self.elements if e.status == "finding"]


# ---------------------------------------------------------------------------
# Eligibility
# ---------------------------------------------------------------------------


def eligible_sources(
    run: StoredRun,
    *,
    source_registry: SourceRegistry,
    extra: Sequence[SourceSpec],
) -> list[str]:
    """The source names a role may be resolved against for ``run``.

    Three groups, in this order: core's own built-ins (every name under the
    ``fabricgym.`` prefix, since core registers only what any run yields
    without a provider), the sources published by the plugin named in the
    run's ``tags.workload``, and any the report itself registered.

    A source counts as published by a workload when the dotted segment
    before its stem is the workload tag — ``acme.trafficgen.qp`` and a bare
    ``trafficgen.qp`` both belong to workload ``trafficgen``. Matching on that
    segment rather than a whole-name prefix is what lets a plugin keep a
    vendor namespace without the report having to know it.

    Every returned name is guaranteed to resolve in ``source_registry``:
    ``roles.resolve_role`` raises ``UnknownSourceError`` for any
    unregistered name in the list it is handed, and one stale ``extra``
    must not cost the report every role it could otherwise have resolved.
    Such a name is dropped with a warning instead.
    """
    workload = (run.manifest.get("tags") or {}).get("workload")
    registered = set(source_registry.names())

    ordered = sorted(registered)
    candidates: list[str] = [name for name in ordered if _is_core(name)] + [
        name for name in ordered if not _is_core(name) and _published_by_workload(name, workload)
    ]
    for spec in extra:
        if spec.name not in candidates:
            candidates.append(spec.name)

    eligible: list[str] = []
    for name in candidates:
        if name in registered:
            eligible.append(name)
        else:
            logger.warning(
                "report_source_not_registered", source=name, run=run.label, action="dropped"
            )
    return eligible


def _is_core(name: str) -> bool:
    return name.startswith(f"{CORE_NAMESPACE}.")


def _published_by_workload(name: str, workload: str | None) -> bool:
    if not workload:
        return False
    parts = name.split(".")
    return len(parts) >= 2 and parts[-2] == workload


# ---------------------------------------------------------------------------
# Binding resolution
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Resolved:
    """One binding, resolved against one run: the frame plus how it got there.

    ``resolution`` is the real ``RoleResolution`` for a role binding — the
    only thing that can distinguish a crashed adapter from absent data — and
    ``None`` for a plain source, where one is synthesized on demand.
    """

    frame: pd.DataFrame | None
    violations: list[SchemaViolation]
    resolution: RoleResolution | None = None

    def as_resolution(self, binding: str) -> RoleResolution:
        if self.resolution is not None:
            return self.resolution
        return RoleResolution(
            frame=self.frame,
            violations=self.violations,
            source_name=binding if self.frame is not None else None,
        )


def resolve_binding(
    binding: str,
    run: StoredRun,
    *,
    kind: BindingKind = "auto",
    source_registry: SourceRegistry = default_source_registry,
    role_registry: RoleRegistry = default_role_registry,
    sources: Sequence[str] | None = None,
) -> tuple[pd.DataFrame | None, list[SchemaViolation]]:
    """Build ``binding``'s frame for ``run``, with any schema violations.

    Shared by ``check()`` and report generation so both see one resolution
    path. ``kind`` says which registry the name is meant for (see
    ``BindingKind``); ``sources`` is the run's eligible source list,
    defaulting to ``eligible_sources(run, ...)``.

    A role binding delegates to ``roles.resolve_role``, which is the single
    place that applies a provider's adapter and validates the result — this
    never re-implements it. A source binding is built and, when the source
    declares a ``schema``, validated against it. A name nothing provides
    resolves to ``(None, [])``: the elements bound to it degrade with their
    own placeholder text, which is what the report renders anyway.

    Raises ``SourceBuildError`` when a builder raises, so the caller can
    classify it; ``roles.AmbiguousRoleError`` propagates unchanged.
    """
    resolved = _resolve(
        binding,
        run,
        kind=kind,
        source_registry=source_registry,
        role_registry=role_registry,
        sources=sources,
    )
    return resolved.frame, resolved.violations


def _resolve(
    binding: str,
    run: StoredRun,
    *,
    kind: BindingKind,
    source_registry: SourceRegistry,
    role_registry: RoleRegistry,
    sources: Sequence[str] | None,
) -> _Resolved:
    if kind != "source" and binding in set(role_registry.names()):
        return _resolve_role(
            binding,
            run,
            source_registry=source_registry,
            role_registry=role_registry,
            sources=sources,
        )
    if kind == "role":
        # Declared a role but registered nowhere. `schema_conforms` takes a
        # role *name* precisely so this degrades the elements bound to it
        # rather than raising out of a listing or a whole report.
        logger.warning("report_role_not_registered", role=binding, run=run.label)
        return _Resolved(frame=None, violations=[])
    return _resolve_source(
        binding,
        run,
        source_registry=source_registry,
        role_registry=role_registry,
        sources=sources,
    )


def _sources_for(
    run: StoredRun, *, source_registry: SourceRegistry, sources: Sequence[str] | None
) -> list[str]:
    """The source names a role or a need may be resolved against.

    ``extra=[]`` is right rather than lossy: a caller holding a report's
    own ``extra_sources`` passes ``sources`` explicitly (``check()`` does,
    via ``sources_by_run``), so this fallback is only reached by a caller
    that has no extras to contribute. Shared by the role and need paths so
    the two cannot drift into resolving against different source sets.
    """
    if sources is not None:
        return list(sources)
    return eligible_sources(run, source_registry=source_registry, extra=[])


def _resolve_role(
    binding: str,
    run: StoredRun,
    *,
    source_registry: SourceRegistry,
    role_registry: RoleRegistry,
    sources: Sequence[str] | None,
) -> _Resolved:
    names = _sources_for(run, source_registry=source_registry, sources=sources)
    try:
        resolution = resolve_role(
            binding,
            run.loader,
            names,
            source_registry=source_registry,
            role_registry=role_registry,
        )
    except UnknownRoleError:
        logger.warning("report_role_not_registered", role=binding, run=run.label)
        return _Resolved(frame=None, violations=[])
    except UnknownSourceError as exc:
        # `eligible_sources` filters unregistered names out, so reaching here
        # means a caller supplied `sources` itself. Degrade the bound
        # elements rather than let one stale name kill the report.
        logger.warning("report_source_not_registered", role=binding, run=run.label, detail=str(exc))
        return _Resolved(frame=None, violations=[])
    except AmbiguousRoleError:
        # Two providers claiming one contract is an authoring conflict with
        # no safe default -- the one condition `resolve_role` raises for on
        # purpose. Wrapping it as a build failure would present a
        # misconfigured installation as a data gap.
        raise
    except Exception as exc:
        # `resolve_role` builds the provider's frame, so a raising builder
        # reaches the caller through here too.
        raise SourceBuildError(binding, run.label, exc) from exc
    return _Resolved(
        frame=resolution.frame, violations=list(resolution.violations), resolution=resolution
    )


def _resolve_source(
    binding: str,
    run: StoredRun,
    *,
    source_registry: SourceRegistry,
    role_registry: RoleRegistry,
    sources: Sequence[str] | None,
) -> _Resolved:
    spec = _source_spec(binding, source_registry)
    if spec is None:
        # Not an error: an unregistered binding degrades the elements bound
        # to it, exactly as a registered source that produced nothing does.
        logger.warning("report_binding_unresolved", binding=binding, run=run.label)
        return _Resolved(frame=None, violations=[])
    if sources is not None and spec.name not in sources:
        # The eligibility rule `eligible_sources` states holds for a direct
        # binding too: a plugin's source has no claim on another workload's
        # run, so it degrades like an unregistered binding rather than being
        # built. `None` means the caller computed no eligibility; unchanged.
        logger.warning("report_source_not_eligible", binding=binding, run=run.label)
        return _Resolved(frame=None, violations=[])
    try:
        frame = _build_source(
            spec,
            run,
            source_registry=source_registry,
            role_registry=role_registry,
            sources=sources,
        )
    except (AmbiguousRoleError, SourceBuildError):
        raise
    except Exception as exc:
        raise SourceBuildError(spec.name, run.label, exc) from exc
    if frame is None or spec.schema is None:
        return _Resolved(frame=frame, violations=[])
    return _Resolved(frame=frame, violations=validate_frame(frame, spec.schema))


RUN_SET_LABEL = "\0run-set"
"""The cache label a ``run_set`` source is built under: no run can carry it."""


def run_set_spec(
    binding: str,
    kind: BindingKind,
    *,
    source_registry: SourceRegistry,
    role_registry: RoleRegistry,
) -> SourceSpec | None:
    """``binding``'s spec when it resolves to a ``grain="run_set"`` source, else None.

    The same precedence as ``_resolve``: a binding that names a role (and is
    not explicitly a source) resolves as the role, never as a run-set source.
    """
    if kind == "role" or (kind != "source" and binding in set(role_registry.names())):
        return None
    if binding not in set(source_registry.names()):
        return None
    spec = source_registry.get(binding)
    return spec if spec.grain == "run_set" else None


def build_run_set(
    spec: SourceSpec,
    runs: Sequence[StoredRun],
    *,
    sources_by_run: Mapping[str, Sequence[str]],
    per_run: Callable[[StoredRun, str], pd.DataFrame | None],
) -> _Resolved:
    """Build a ``run_set`` source once over ``runs``.

    Eligible only when it is eligible for every run: a run-set frame mixes
    the runs, so a source a run's workload does not publish has no claim on
    that run. ``per_run(run, name)`` serves the builder's ``frame`` callback.
    Raises ``SourceBuildError`` (run ``"run set"``) when the builder raises.
    """
    if not runs or any(spec.name not in sources_by_run.get(r.label, ()) for r in runs):
        return _Resolved(frame=None, violations=[])
    owner = {id(run.loader): run for run in runs}

    def frame(loader: Any, name: str) -> pd.DataFrame | None:
        run = owner.get(id(loader))
        return None if run is None else per_run(run, name)

    try:
        built = cast(RunSetBuilder, spec.builder)([run.loader for run in runs], frame=frame)
    except Exception as exc:
        raise SourceBuildError(spec.name, "run set", exc) from exc
    if built is None or spec.schema is None:
        return _Resolved(frame=built, violations=[])
    return _Resolved(frame=built, violations=validate_frame(built, spec.schema))


def _build_source(
    spec: SourceSpec,
    run: StoredRun,
    *,
    source_registry: SourceRegistry,
    role_registry: RoleRegistry,
    sources: Sequence[str] | None,
) -> pd.DataFrame | None:
    """Build ``spec``'s frame, satisfying its declared needs first.

    A source with no needs is called with the loader alone, which is
    every core table but one — this is the whole reason the needs
    channel is a separate keyword rather than a widened signature.
    """
    if not spec.needs:
        return cast(Builder, spec.builder)(run.loader)

    names = _sources_for(run, source_registry=source_registry, sources=sources)
    needed: dict[str, pd.DataFrame | None] = {}
    for need in spec.needs:
        selector = need.name
        resolution = _resolve_need(
            need,
            run,
            source_registry=source_registry,
            role_registry=role_registry,
            sources=names,
        )
        _report_need_resolution(selector, resolution, spec=spec, run=run)
        if resolution.frame is None and (not need.optional or need.on_missing == "empty"):
            if not need.optional:
                # `optional=False` says this source cannot build without the
                # need, so yielding nothing is correct -- but doing it
                # silently would leave no record of which need was missing.
                logger.warning(
                    "report_required_need_missing",
                    need=selector,
                    source=spec.name,
                    run=run.label,
                )
            # `null_columns` is the case that builds anyway.
            return None
        needed[selector] = resolution.frame
    return cast(NeedingBuilder, spec.builder)(run.loader, needed=needed)


def _report_need_resolution(
    selector: str, resolution: RoleResolution, *, spec: SourceSpec, run: StoredRun
) -> None:
    """Log what a need's provider reported beyond its frame.

    ``resolve_role`` returns schema violations and a crashed adapter as
    data rather than raising, so that a drifted or broken provider
    degrades only what depends on it. On the role path ``_resolve_role``
    carries both onto ``_Resolved`` for ``check()`` to classify; a need
    has no such slot -- the consuming source's own ``_Resolved`` is about
    the consumer's frame and schema, and folding a provider's violations
    into it would report them against the wrong table. Logging is
    therefore where they surface, because the alternative is that a
    provider whose adapter raised is indistinguishable from no provider
    at all: null columns and no record anywhere.
    """
    if resolution.adapter_error is not None:
        logger.warning(
            "report_need_adapter_failed",
            need=selector,
            source=spec.name,
            provider=resolution.source_name,
            error=resolution.adapter_error,
            run=run.label,
        )
    if resolution.violations:
        logger.warning(
            "report_need_provider_violations",
            need=selector,
            source=spec.name,
            provider=resolution.source_name,
            violations=[
                f"{violation.kind}:{violation.column}:{violation.detail}"
                for violation in resolution.violations
            ],
            run=run.label,
        )


def _resolve_need(
    need: Need,
    run: StoredRun,
    *,
    source_registry: SourceRegistry,
    role_registry: RoleRegistry,
    sources: Sequence[str] | None,
) -> RoleResolution:
    """Resolve one need against the run's eligible sources.

    A need names a role when one is registered under it, and a source
    otherwise — the same role-first precedence ``_resolve`` applies to a
    chart's ``auto`` binding.

    An absent provider arrives as a ``RoleResolution`` with no frame, so
    it costs only the columns that depend on it. Two conditions do raise:
    ``AmbiguousRoleError``, because two publishers claiming one contract
    is a misconfigured installation that reporting as a data gap would
    hide; and a provider whose builder raised, as a ``SourceBuildError``
    naming the *need* rather than the source that declared it.
    """
    names = _sources_for(run, source_registry=source_registry, sources=sources)
    selector = need.name
    try:
        if selector in set(role_registry.names()):
            return resolve_role(
                selector,
                run.loader,
                names,
                source_registry=source_registry,
                role_registry=role_registry,
            )
        spec = _source_spec(selector, source_registry)
        if spec is None:
            logger.warning("report_need_unresolved", need=selector, run=run.label)
            return RoleResolution(frame=None, violations=[], source_name=None)
        # One level deep: a needed source is built without its own needs.
        # A needed source that declares needs of its own therefore has a
        # `NeedingBuilder` the call below cannot satisfy; that is a
        # `TypeError` and, through the `except` clause here, a whole dead
        # report. Passing it over costs only the consumer's columns --
        # the same guard `roles.resolve_role` applies for the same reason.
        if spec.needs:
            logger.warning(
                "report_need_provider_needs_unsatisfiable",
                need=selector,
                source=spec.name,
                needs=[inner.name for inner in spec.needs],
                run=run.label,
            )
            return RoleResolution(frame=None, violations=[], source_name=spec.name)
        frame = cast(Builder, spec.builder)(run.loader)
        return RoleResolution(frame=frame, violations=[], source_name=spec.name)
    except AmbiguousRoleError:
        raise
    except Exception as exc:
        # Named for the need, not for the source that declared it: the
        # provider's builder is what raised, and blaming the consumer
        # would send a reader to the wrong module.
        raise SourceBuildError(selector, run.label, exc) from exc


def _source_spec(binding: str, source_registry: SourceRegistry) -> SourceSpec | None:
    """``binding`` as a qualified name, else as a bare core slug."""
    for name in (binding, f"{CORE_NAMESPACE}.{binding}"):
        try:
            return source_registry.get(name)
        except UnknownSourceError:
            continue
    return None


# ---------------------------------------------------------------------------
# check()
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Judged:
    """One requirement's outcome plus how diagnostic it is.

    The rank travels with the outcome because it is only computable where
    the check happened — the top rank depends on
    ``RoleResolution.adapter_error``, which ``_classify`` can no longer see.
    """

    outcome: Outcome
    rank: int


@dataclass
class _Element:
    """One thing ``check()`` classifies, and the requirements that judge it.

    ``spec`` is the chart spec this element renders from, and ``None`` for
    the report and section elements, which render no chart. It is kept
    because a chart's *bound source* may declare requirements of its own
    (``SourceSpec.requirements``), and deciding which of them apply needs
    both the bindings and the columns this particular chart reads — see
    ``_attach_source_requirements``.
    """

    key: str
    requirements: list[Requirement]
    per_fabric: bool
    binding_kinds: dict[str, BindingKind] = field(default_factory=dict)
    spec: ChartSpec | None = None

    def binding_kind(self, binding: str) -> BindingKind:
        return self.binding_kinds.get(binding, "auto")


@dataclass
class _Resolver:
    """Resolves and caches every (run, binding, kind) triple ``check()`` needs."""

    source_registry: SourceRegistry
    role_registry: RoleRegistry
    sources_by_run: dict[str, list[str]]
    cache: dict[tuple[str, str, BindingKind], _Resolved] = field(default_factory=dict)
    runs: Sequence[StoredRun] = ()
    """Every run of the report, for ``run_set`` sources."""
    set_errors: dict[tuple[str, str, BindingKind], SourceBuildError] = field(default_factory=dict)
    """A run-set build that raised, kept so it is attempted once, not once per run."""

    def build(self, run: StoredRun, binding: str, kind: BindingKind) -> _Resolved:
        """Resolve and cache, letting ``SourceBuildError`` reach the caller."""
        key = (run.label, binding, kind)
        spec = self.run_set(binding, kind)
        if spec is not None and key not in self.cache:
            set_key = (RUN_SET_LABEL, binding, kind)
            if set_key in self.set_errors:
                raise self.set_errors[set_key]
            if set_key not in self.cache:
                try:
                    self.cache[set_key] = build_run_set(
                        spec, self.runs, sources_by_run=self.sources_by_run, per_run=self._per_run
                    )
                except SourceBuildError as exc:
                    self.set_errors[set_key] = exc
                    raise
            self.cache[key] = self.cache[set_key]
        if key not in self.cache:
            self.cache[key] = _resolve(
                binding,
                run,
                kind=kind,
                source_registry=self.source_registry,
                role_registry=self.role_registry,
                sources=self.sources_by_run[run.label],
            )
        return self.cache[key]

    def get(self, run: StoredRun, binding: str, kind: BindingKind) -> _Resolved:
        """The cached resolution, or an empty one when the build failed."""
        return self.cache.get((run.label, binding, kind), _Resolved(frame=None, violations=[]))

    def run_set(self, binding: str, kind: BindingKind) -> SourceSpec | None:
        return run_set_spec(
            binding, kind, source_registry=self.source_registry, role_registry=self.role_registry
        )

    def _per_run(self, run: StoredRun, name: str) -> pd.DataFrame | None:
        try:
            return self.build(run, name, "source").frame
        except SourceBuildError:
            return None


def _prepare(
    runs: Sequence[StoredRun],
    *,
    source_registry: SourceRegistry,
    role_registry: RoleRegistry,
    extra_sources: Sequence[SourceSpec],
) -> list[str] | tuple[list[StoredRun], _Resolver, SourceRegistry]:
    """What ``check()`` and ``applies()`` both start from: discovery, the
    merged registry, disambiguated labels and a resolver over the runs; or
    the refusals that stop either before any binding is resolved."""
    discover()

    if not runs:
        # `all()` over no runs is `True`, so every requirement a report
        # declares would be vacuously satisfied. Refuse rather than report
        # a fabric as compliant when nothing was measured.
        return ["no runs to check this report against"]

    registry = effective_registry(source_registry, extra_sources)
    run_list = list(runs)
    dedupe_topology_names([run.loader for run in run_list])
    duplicates = sorted(
        {run.label for run in run_list if [r.label for r in run_list].count(run.label) > 1}
    )
    if duplicates:
        # `dedupe_topology_names` resolves same-fabric collisions on its own,
        # so a surviving duplicate means a caller passed the same explicit
        # `label=` twice. Every status and verdict names its run, and the
        # resolution cache is keyed by label, so continuing would silently
        # attribute one run's results to another.
        return [f"runs share a label, which makes results unattributable: {duplicates}"]
    resolver = _Resolver(
        source_registry=registry,
        role_registry=role_registry,
        sources_by_run={
            run.label: eligible_sources(run, source_registry=registry, extra=extra_sources)
            for run in run_list
        },
        runs=run_list,
    )

    return run_list, resolver, registry


def applies(
    report: Report,
    runs: Sequence[StoredRun],
    *,
    source_registry: SourceRegistry = default_source_registry,
    role_registry: RoleRegistry = default_role_registry,
    extra_sources: Sequence[SourceSpec] = (),
) -> list[str]:
    """Why ``report`` does not apply to ``runs``; an empty list when it does.

    Judges only the report's own report-scoped requirements (the ones whose
    unmet outcome refuses the report), building only the bindings those name
    and never a chart's sources, so it is cheap enough to ask for every run
    of a list. ``check()`` can still refuse a report this admits, when a
    chart source's builder raises.

    Args:
        report: The report to judge.
        runs: The stored runs it would be generated from.
        source_registry: Where source names resolve; the installed sources by default.
        role_registry: Where role names resolve; the installed roles by default.
        extra_sources: Sources to consider in addition to the registry's.

    Returns:
        The reasons the report does not apply; empty when it does.

    Since: v1.0.0
    """
    prepared = _prepare(
        runs,
        source_registry=source_registry,
        role_registry=role_registry,
        extra_sources=extra_sources,
    )
    if isinstance(prepared, list):
        return prepared
    run_list, resolver, _ = prepared
    element = _elements(report)[0]
    for requirement in element.requirements:
        if requirement.kind == "run" or requirement.binding is None:
            continue
        kind = element.binding_kind(requirement.binding)
        try:
            for run in run_list:
                resolver.build(run, requirement.binding, kind)
        except SourceBuildError as exc:
            return [str(exc)]
    outcomes = [
        outcome
        for requirement in element.requirements
        for outcome in _evaluate(requirement, element, run_list, resolver)
    ]
    return _refusals(outcomes)


def check(
    report: Report,
    runs: Sequence[StoredRun],
    *,
    source_registry: SourceRegistry = default_source_registry,
    role_registry: RoleRegistry = default_role_registry,
    extra_sources: Sequence[SourceSpec] = (),
) -> Compatibility:
    """Classify ``runs`` against ``report`` without rendering anything.

    Before any of that, each chart element picks up the requirements its
    *bound source* declares (``_attach_source_requirements``): validity is
    the knowledge of whoever built the table, so it travels with the
    source and is judged here alongside the report's own.

    Evaluation is ordered for cost, and the order is part of the contract:

    1. Report-scoped requirements whose ``kind`` is ``"run"``. These read
       only the manifest, so an unmet one refuses immediately — before a
       single source is built. This is the one genuinely cheap filter
       ``check()`` offers.
    2. Every source the remaining requirements, charts and criteria touch,
       per run. A builder that raises becomes a report-scoped refusal
       naming the source *and the run*, carrying the exception message —
       so two runs failing the same builder give two refusals, which is
       the more useful answer. Only byte-identical messages collapse (the
       same binding requested under two kinds). Since a refusal already
       means the report cannot be generated, classification stops there
       rather than doing the rest of the work for nothing.

    A refusal therefore has two shapes, both honest. Refused in phase 1 or
    2, ``elements`` and ``criteria`` are empty because nothing was
    computed. Refused by a report-scoped requirement that needed a built
    frame, both are populated, because classification had already run.
    3. The remaining requirements, at section, chart and per-run scope,
       producing one ``ElementStatus`` per element — or per (element, run)
       for ``per_run`` scope and for any chart in a ``per_fabric`` section.
    4. Acceptance criteria, through ``resolve_binding``.

    Runs sharing a topology name are disambiguated first, via the same
    ``_common.dedupe_topology_names`` the report already uses: every status
    and verdict names its run, and two identical labels would make "which
    run?" unanswerable.

    **Known trait: this mutates the loaders it is handed.**
    ``dedupe_topology_names`` sets each loader's private display-name
    override in place, so a caller reading ``run.loader.topology_name()``
    after ``check()`` may see a disambiguated name it did not set. That is
    accepted rather than designed around, for three reasons: the mutation
    is idempotent by construction, since that function derives both its
    collision count and the override it writes from the never-overridden
    ``topology_base_name()`` — so ``check()`` and report generation can
    both run over one set of loaders, in either order, without compounding
    it; it is pre-existing behaviour in the report being ported, not
    something introduced here; and distinct labels are exactly what a
    per-run status needs in order to name its run at all.

    Disambiguation appends each run's directory name, so two runs in
    identically-named directories still come out sharing a label. That is
    not something to paper over — they genuinely cannot be told apart — and
    it is refused just below.

    ``extra_sources`` are the report's own sources; they are registered
    alongside ``source_registry`` for the duration of the call, and a name
    already registered there raises ``DuplicateSourceError`` rather than
    silently shadowing it.

    Args:
        report: The report definition to check.
        runs: The stored runs to check it over. Their loaders' display names
            may be changed in place (see above).
        source_registry: Where chart and criterion bindings are looked up;
            the process-wide registry by default.
        role_registry: Where role bindings are looked up; the process-wide
            registry by default.
        extra_sources: Sources the report brings with it, registered beside
            ``source_registry`` for this call only.

    Returns:
        The refusals, per-element statuses and criterion verdicts; nothing is
        written.

    Raises:
        DuplicateSourceError: An ``extra_sources`` name is already in
            ``source_registry``.

    Since: v1.0.0
    """
    # An installed role/source pack reaches the default registries only
    # through its entry points, so a report whose charts bind a
    # plugin-published role renders nothing -- silently, and identically to
    # the plugin not being installed -- if discovery never ran. Called here
    # rather than at the CLI because `check()` is the one path both the CLI
    # and a library caller traverse (`generate()` calls it), and because the
    # same reasoning already puts `discover_plugins()` inside
    # `_common.workload_chart_sections`. Idempotent, but not free: each call
    # re-scans installed distribution metadata via `entry_points()`, and only
    # the re-registration it then skips is a dict lookup.
    #
    # Deliberately unconditional on the registry arguments: discovery
    # populates the process-global defaults, which leaves a caller that
    # passed its own registry unaffected.
    prepared = _prepare(
        runs,
        source_registry=source_registry,
        role_registry=role_registry,
        extra_sources=extra_sources,
    )
    if isinstance(prepared, list):
        return Compatibility(refusals=prepared, elements=[], criteria=[])
    run_list, resolver, registry = prepared

    elements = _elements(report)
    # A bound source's own validity requirements judge the element bound to
    # it, and only the registry knows which source that is -- so they are
    # attached here rather than in `_elements`, which sees only the report.
    _attach_source_requirements(
        elements,
        run_list,
        source_registry=registry,
        role_registry=role_registry,
        sources_by_run=resolver.sources_by_run,
    )
    # Report-scoped outcomes are collected apart from the rest: at that
    # scope, unmet means there is nothing left to render, so it becomes a
    # refusal rather than a degradation of whichever element happened to
    # declare it. Scope decides, not the declaring element.
    report_outcomes: list[tuple[str | None, _Judged]] = []
    element_outcomes: dict[str, list[tuple[str | None, _Judged]]] = {e.key: [] for e in elements}

    # (1) Manifest-only fast path.
    fast: set[int] = set()
    for element in elements:
        for requirement in element.requirements:
            if requirement.scope != "report" or requirement.kind != "run":
                continue
            fast.add(id(requirement))
            report_outcomes.extend(_evaluate(requirement, element, run_list, resolver))
    refusals = _refusals(report_outcomes)
    if refusals:
        return Compatibility(refusals=refusals, elements=[], criteria=[])

    # (2) Build what is left to judge over.
    build_refusals: list[str] = []
    needed = _needed(report, elements)
    for run in run_list:
        for binding, kind in needed:
            try:
                resolver.build(run, binding, kind)
            except SourceBuildError as exc:
                message = str(exc)
                if message not in build_refusals:
                    build_refusals.append(message)
    if build_refusals:
        return Compatibility(refusals=build_refusals, elements=[], criteria=[])

    # (3) Everything else, at the scope it declares.
    for element in elements:
        for requirement in element.requirements:
            if id(requirement) in fast:
                continue
            evaluated = _evaluate(requirement, element, run_list, resolver)
            if requirement.scope == "report":
                report_outcomes.extend(evaluated)
            else:
                element_outcomes[element.key].extend(evaluated)

    refusals = _refusals(report_outcomes)
    # A report-scoped finding is still a stated result and belongs under
    # results; only its unmet siblings became refusals above.
    statuses = [
        status
        for status in _statuses(report.id, report_outcomes, run_list)
        if status.status == "finding"
    ]
    for element in elements:
        statuses.extend(_statuses(element.key, element_outcomes[element.key], run_list))

    criteria = _evaluate_criteria(report, run_list, resolver)
    return Compatibility(refusals=refusals, elements=statuses, criteria=criteria)


def _evaluate_criteria(
    report: Report, runs: Sequence[StoredRun], resolver: _Resolver
) -> list[CriterionResult]:
    """Every criterion's verdict, each read from its *own* binding's frame.

    One ``evaluate_criteria`` call with one resolver. That is possible
    because ``criteria.Resolver`` receives the criterion's ``Value``, which
    carries the binding *and* — by its type — which registry it names. A
    report may legitimately hold a ``FromRole`` and a ``FromSource`` on one
    name, since a source and a role are explicitly allowed to share a stem;
    a resolver handed only the name could not tell them apart and would
    serve both from one frame, reporting a number computed from the wrong
    table as a verdict. Passing the ``Value`` makes that structurally
    impossible rather than something each caller has to avoid.
    """

    def resolver_fn(value: Value, label: str) -> pd.DataFrame | None:
        return resolver.get(by_label[label], value.binding, _value_kind(value)).frame

    by_label = {run.label: run for run in runs}
    return evaluate_criteria(report.criteria, [run.label for run in runs], resolver=resolver_fn)


def effective_registry(
    source_registry: SourceRegistry, extra: Sequence[SourceSpec]
) -> SourceRegistry:
    """``source_registry`` plus ``extra``, without mutating the caller's.

    Public because report generation needs the same merged registry
    ``check()`` judges against: the two must resolve a report's own sources
    identically, and assembling that registry twice is how they would
    quietly stop doing so.
    """
    registry = SourceRegistry()
    for name in source_registry.names():
        registry.register(source_registry.get(name))
    for spec in extra:
        registry.register(spec)
    return registry


def _elements(report: Report) -> list[_Element]:
    """Every classifiable element, report first, then sections and charts.

    A ``WorkloadSlot`` contributes nothing: its charts are resolved at
    generate time from whichever workload the runs used, so there is
    nothing declared or derivable to judge yet.
    """
    elements = [_Element(key=report.id, requirements=list(report.requires), per_fabric=False)]
    for entry in report.sections:
        if isinstance(entry, WorkloadSlot):
            continue
        elements.append(
            _Element(key=entry.key, requirements=list(entry.requires), per_fabric=False)
        )
        for chart in entry.charts:
            elements.append(
                _Element(
                    key=chart.id,
                    requirements=[*chart.requires, *derive_requirements(chart)],
                    per_fabric=entry.per_fabric,
                    binding_kinds=_binding_kinds(chart.chart),
                    spec=chart.chart,
                )
            )
    return elements


def _attach_source_requirements(
    elements: Sequence[_Element],
    runs: Sequence[StoredRun],
    *,
    source_registry: SourceRegistry,
    role_registry: RoleRegistry,
    sources_by_run: dict[str, list[str]],
) -> None:
    """Add each chart's bound source's own requirements to that chart.

    A provider ships validity rules with its source, because the validity
    of a table is the knowledge of whoever built it: whether a chassis
    armed its latency instrumentation is not something a report can
    declare, and a report that tried would have to name the vendor to do
    it. So the requirement travels on ``SourceSpec.requirements`` and this
    is where it reaches the element bound to that source.

    Two rules decide what applies.

    **Column scope.** A requirement naming ``columns`` applies only to an
    element that reads at least one of them. This is load-bearing rather
    than an optimisation: the motivating requirement suppresses latency
    columns that hold timestamp-wrap noise, and the same source also
    carries retransmission counters that are perfectly good — a
    source-wide reading would suppress a ReTx heatmap for a reason that
    says nothing about it. A requirement naming no columns speaks about
    the whole table and applies to every element bound to it.

    **Provider resolution is per run, and the results are unioned.** Which
    source fills a role depends on the run (its eligible source list does),
    so a requirement is attached when *any* run's provider declares it, and
    a run that resolved no such provider judges it on its own terms — the
    frame is then ``None`` and the requirement's ``unknown`` policy
    decides. Attaching per run instead would mean one element's
    requirements differed between runs, which the element vocabulary has no
    way to express.

    That union has one consequence worth naming, because it is not
    currently reachable and so nothing would catch it: if a run set mixed
    *two* providers filling one role, each run is still judged on its own
    frame, so provider A's validity rule would judge provider B's table.
    No installed set publishes one role twice today (``resolve_role``
    raises ``AmbiguousRoleError`` when two eligible sources claim one role
    within a single run, which is the near neighbour of this case), and a
    per-run requirement set is what it would take to fix — the same
    structural reason recorded above. Read as a limit on mixed-provider run
    sets, not as a property of this rule.

    Mutates ``elements`` in place, before ``check()`` computes what to
    build, so a requirement's binding is resolved like any other.
    """
    for element in elements:
        if element.spec is None:
            continue
        columns = referenced_columns_by_binding(element.spec)
        seen: set[int] = {id(requirement) for requirement in element.requirements}
        for binding, kind in _binding_pairs(element.spec):
            for spec in _providers(
                binding,
                kind,
                runs,
                source_registry=source_registry,
                role_registry=role_registry,
                sources_by_run=sources_by_run,
            ):
                for requirement in spec.requirements:
                    if id(requirement) in seen:
                        continue
                    if requirement.columns and not set(requirement.columns) & columns.get(
                        binding, set()
                    ):
                        continue
                    seen.add(id(requirement))
                    element.requirements.append(requirement)


def _providers(
    binding: str,
    kind: BindingKind,
    runs: Sequence[StoredRun],
    *,
    source_registry: SourceRegistry,
    role_registry: RoleRegistry,
    sources_by_run: dict[str, list[str]],
) -> list[SourceSpec]:
    """The sources that could fill ``binding`` for any of ``runs``.

    A role binding resolves through eligibility, the same way
    ``resolve_role`` does, so a source published by a workload no run used
    contributes nothing. A source binding is itself, whether or not it is
    eligible for anything: naming a source is deliberate provider
    coupling, and its own declared validity travels with it.
    """
    if kind != "source" and binding in set(role_registry.names()):
        eligible = {name for run in runs for name in sources_by_run.get(run.label, [])}
        return [spec for spec in source_registry.providing(binding) if spec.name in eligible]
    spec = _source_spec(binding, source_registry)
    return [spec] if spec is not None else []


def _binding_pairs(spec: ChartSpec) -> list[tuple[str, BindingKind]]:
    """Each of ``spec``'s bindings paired with the registry it names.

    Taken from which of ``role``/``source``/``source_key`` is actually set,
    never guessed from the name — a source and a role are free to share a
    stem, so the string alone cannot tell them apart.

    A *list of pairs* rather than a name-keyed mapping: an
    ``ExpandableTableSpec`` whose summary and detail bind the same name with
    different kinds names two genuinely different tables, and keying by
    name alone would collapse them and leave one frame unbuilt. Summary
    first, then detail, matching ``derive.referenced_bindings``.
    """
    pairs: list[tuple[str, BindingKind]] = [(spec.binding, "role" if spec.role else "source")]
    if isinstance(spec, ExpandableTableSpec):
        pairs.append((spec.detail.binding, "role" if spec.detail.role else "source"))
    return pairs


def _binding_kinds(spec: ChartSpec) -> dict[str, BindingKind]:
    """``_binding_pairs`` as a name lookup, for resolving a requirement's
    ``binding`` — which is only ever a name.

    When an ``ExpandableTableSpec``'s two bindings share a name but differ
    in kind, the summary's kind wins. That is a real (documented, not
    silent) limitation rather than a choice: ``derive
    .referenced_columns_by_binding`` merges same-named bindings into one
    entry, so derivation emits a single set of requirements carrying only
    that name, and there is nothing left to distinguish them by. The effect
    is over-requiring against the summary frame — a degradation — never a
    requirement judged against the wrong table's data.
    """
    kinds: dict[str, BindingKind] = {}
    for binding, kind in _binding_pairs(spec):
        kinds.setdefault(binding, kind)
    return kinds


def _needed(report: Report, elements: Sequence[_Element]) -> list[tuple[str, BindingKind]]:
    """Every (binding, kind) pair step 3 and step 4 will read, in order.

    Charts' bindings are included directly as well as through their derived
    requirements: a chart is rendered from its frame whether or not a
    requirement happens to mention it, so ``check()`` must prove the frame
    can be built.
    """
    needed: dict[tuple[str, BindingKind], None] = {}
    for element in elements:
        for requirement in element.requirements:
            if requirement.binding is not None:
                needed[(requirement.binding, element.binding_kind(requirement.binding))] = None
    for entry in report.sections:
        if isinstance(entry, WorkloadSlot):
            continue
        for chart in entry.charts:
            for pair in _binding_pairs(chart.chart):
                needed[pair] = None
    for criterion in report.criteria:
        needed[(criterion.value.binding, _value_kind(criterion.value))] = None
    return list(needed)


def _value_kind(value: Value) -> BindingKind:
    """The registry a criterion ``Value``'s type names.

    Carried alongside the binding everywhere it is used, never derived from
    the binding alone: two criteria on one name with different kinds read
    two different frames, and collapsing them would serve both from
    whichever kind won.
    """
    return "role" if isinstance(value, FromRole) else "source"


def _evaluate(
    requirement: Requirement,
    element: _Element,
    runs: Sequence[StoredRun],
    resolver: _Resolver,
) -> list[tuple[str | None, _Judged]]:
    """Check ``requirement`` over ``runs``, at the granularity it declares.

    Per-run when the requirement says ``per_run``, or when a chart-scoped
    requirement sits on a chart in a ``per_fabric`` section — that section
    renders one item per fabric, so each fabric's item must be able to
    degrade alone. Otherwise the per-run outcomes are folded into one
    through the requirement's ``quantifier``.
    """
    assert requirement.scope is not None, "placement and SourceSpec guarantee a scope"
    if (
        runs
        and requirement.kind != "run"
        and requirement.binding is not None
        and resolver.run_set(requirement.binding, element.binding_kind(requirement.binding))
    ):
        # One frame over the whole set: judged once, never per run.
        return [(None, _check(requirement, element, runs[0], resolver))]
    per_run = [(run, _check(requirement, element, run, resolver)) for run in runs]
    if requirement.scope == "per_run" or (element.per_fabric and requirement.scope == "chart"):
        return [(run.label, judged) for run, judged in per_run]
    return [(None, _combine(requirement.quantifier, [j for _, j in per_run]))]


def _check(
    requirement: Requirement, element: _Element, run: StoredRun, resolver: _Resolver
) -> _Judged:
    """One ``check`` call, dispatched on ``kind`` — and never allowed to raise.

    ``kind`` selects the shape: a ``DataFrame | None`` for ``"source"``, the
    run's loader for ``"run"``, a ``RoleResolution`` for ``"resolution"``
    (which is what lets ``schema_conforms`` tell a crashed adapter from
    drifted columns from no data at all). A requirement's ``check`` is
    author-supplied code, so one that misbehaves is reported as unmet
    against the element it judges rather than costing every other element
    its classification.

    Also returns how diagnostic the outcome is, so ``_classify`` can pick an
    element's message by informativeness instead of emission order. The top
    rank is read off real state — ``RoleResolution.adapter_error`` — rather
    than sniffed from the message text.
    """
    try:
        if requirement.kind == "run":
            return _Judged(requirement.check(run.loader), _RANK_PREDICATE)
        if requirement.binding is None:
            # `Requirement.__post_init__` rejects this at construction;
            # kept total rather than trusted away.
            return _Judged(
                Outcome("unmet", f"requirement {requirement.statement!r} names no binding"),
                _RANK_PREDICATE,
            )
        resolved = resolver.get(run, requirement.binding, element.binding_kind(requirement.binding))
        if requirement.kind == "source":
            return _Judged(requirement.check(resolved.frame), _source_rank(resolved))
        resolution = resolved.as_resolution(requirement.binding)
        return _Judged(requirement.check(resolution), _resolution_rank(resolution))
    except Exception as exc:
        return _Judged(
            Outcome(
                "unmet",
                f"requirement {requirement.statement!r} could not be evaluated "
                f"for run {run.label!r}: {exc}",
            ),
            _RANK_PREDICATE,
        )


def _source_rank(resolved: _Resolved) -> int:
    """How diagnostic a ``"source"``-kind unmet is, given what resolved.

    With no usable frame there is nothing to diagnose beyond "no data", so
    this ties with every other no-frame reason and loses to nothing — see
    the rank constants on why that is what preserves parity. With a frame
    in hand, an unmet can only be a genuine missing-column finding.
    """
    if resolved.frame is None or resolved.frame.empty:
        return _RANK_NO_FRAME
    return _RANK_MISSING_COLUMNS


def _resolution_rank(resolution: RoleResolution) -> int:
    """How diagnostic a ``"resolution"``-kind unmet is.

    The three states ``RoleResolution`` exists to separate, ranked by what
    they tell a reader: a crashed adapter is a definite defect in a
    provider and outranks everything; schema violations name real drift in
    a frame that was built; no frame at all says nothing the availability
    reason does not already say.
    """
    if resolution.adapter_error is not None:
        return _RANK_ADAPTER_ERROR
    if resolution.frame is None:
        return _RANK_NO_FRAME
    return _RANK_SCHEMA_VIOLATION


def _combine(quantifier: Quantifier, judged: Sequence[_Judged]) -> _Judged:
    """Fold per-run outcomes into one, per ``Requirement.quantifier``.

    ``"all"`` is satisfied only when every run is; ``"any"`` when at least
    one is — the reading ``Requirement`` documents. A finding survives the
    fold when nothing was satisfied outright, because it is a result rather
    than a gap and must not be downgraded to one.
    """
    statuses = [item.outcome.status for item in judged]
    if quantifier == "all":
        if all(status == "satisfied" for status in statuses):
            return _first(judged, "satisfied")
        if "unmet" in statuses:
            return _first(judged, "unmet")
        return _first(judged, "finding")
    if "satisfied" in statuses:
        return _first(judged, "satisfied")
    if "finding" in statuses:
        return _first(judged, "finding")
    return _first(judged, "unmet")


def _first(judged: Sequence[_Judged], status: str) -> _Judged:
    return next(item for item in judged if item.outcome.status == status)


def _statuses(
    key: str, outcomes: Sequence[tuple[str | None, _Judged]], runs: Sequence[StoredRun]
) -> list[ElementStatus]:
    """Fold one element's requirement outcomes into its rendered status(es).

    An element with no requirements yields nothing — there was no claim to
    classify. When any of its requirements was evaluated per run, the
    element's statuses are per run and the run-set-wide outcomes are
    broadcast into every run's bucket: a per-fabric element renders one item
    per fabric, and each item needs the whole verdict that applies to it.
    """
    if not outcomes:
        return []
    if any(label is not None for label, _ in outcomes):
        buckets: list[tuple[str | None, list[_Judged]]] = [
            (
                run.label,
                [judged for label, judged in outcomes if label in (run.label, None)],
            )
            for run in runs
        ]
    else:
        buckets = [(None, [judged for _, judged in outcomes])]

    return [ElementStatus(key=key, run=label, **_classify(bucket)) for label, bucket in buckets]


def _classify(judged: Sequence[_Judged]) -> dict[str, Any]:
    """One element slot, one classification — findings first, then the most
    diagnostic gap.

    A finding outranks an unmet within one element on purpose. The element
    has a single slot; a finding is a stated result *about* that slot, and
    the motivating case is precisely one where availability is unmet
    *because* the interesting condition holds (no queue crossed the noise
    floor, so the watermark source produced nothing). Reporting that as a
    gap would turn the best possible outcome into missing data.

    Among unmet outcomes the message is chosen by rank, most diagnostic
    first (adapter error, schema violations, a domain predicate, missing
    columns, source unavailable) — *not* by the order
    ``derive_requirements`` happens to emit them in, which would report a
    provider whose adapter crashed as an unremarkable "no data"
    placeholder. Every unmet message is kept on ``unmet_messages`` in that
    same order, so choosing one for the slot discards nothing; ``message``
    stays a single string because the slot renders one.
    """
    unmet = sorted(
        (item for item in judged if item.outcome.status == "unmet"), key=lambda item: item.rank
    )
    messages = tuple(item.outcome.message for item in unmet)
    for item in judged:
        if item.outcome.status == "finding":
            return {
                "status": "finding",
                "message": item.outcome.message,
                "unmet_messages": messages,
            }
    if unmet:
        return {
            "status": "unmet",
            "message": unmet[0].outcome.message,
            "unmet_messages": messages,
        }
    return {"status": "render", "message": "", "unmet_messages": ()}


def _refusals(outcomes: Sequence[tuple[str | None, _Judged]]) -> list[str]:
    """The report element's unmet outcomes, as refusal messages.

    Report scope is the one scope where unmet means "there is nothing left
    to render", so it is reported as a refusal rather than a degradation. A
    finding cannot rescue it: a report-scoped gap refuses regardless, which
    is why this looks at the outcomes directly rather than going through
    ``_classify``'s finding-first precedence.
    """
    refusals: list[str] = []
    for label, judged in outcomes:
        if judged.outcome.status != "unmet":
            continue
        message = judged.outcome.message or "a report-scoped requirement is unmet"
        if label is not None:
            message = f"{message} (run {label!r})"
        if message not in refusals:
            refusals.append(message)
    return refusals
