"""Requirement value types: what a report declares about its input runs.

A requirement is data plus one ``check`` callable, not a subclass
hierarchy — so a report's requirements can be listed and their
``statement`` rendered (e.g. in a "what this report needs" panel)
without executing anything. ``check`` receives one of three shapes,
selected by ``kind``, and a later evaluation task dispatches on
``kind`` alone to decide *what shape* to pass — the three must never
mix within one literal:

- ``"source"``: a ``pd.DataFrame`` (or ``None``, for a source with
  nothing to hand over this run).
- ``"run"``: a ``RunDataLoader``.
- ``"resolution"``: a ``roles.RoleResolution`` — the already-computed
  result of ``roles.resolve_role``, carrying the frame, any schema
  violations, and any adapter failure together. ``schema_conforms`` is
  the one factory that uses this kind, precisely because it needs to
  tell "the adapter crashed" apart from "the frame drifted" apart from
  "there was no frame at all" — three states a bare frame cannot
  distinguish among.

``kind`` alone says what shape ``check`` wants; ``binding`` says *which*
source or role to build that shape from, and it is mandatory for the two
non-``"run"`` kinds. Without it an evaluator handed a list of
requirements could not tell which of an element's bindings a given
``source_available`` or ``columns_present`` speaks about — a real
ambiguity for ``ExpandableTableSpec``, which binds two tables whose
column sets are deliberately kept apart (see ``derive.py``'s
``referenced_columns_by_binding``). Recovering the name by parsing
``statement`` would make prose load-bearing, and checking every
requirement against every binding of its element would re-introduce
exactly the over-requiring that derivation exists to prevent.

Checking a requirement produces one of three outcomes, not two:
``satisfied``, ``unmet``, or ``finding``. A finding is a stated result
that renders in place of a chart and is *not* a gap — the motivating
case is a fabric whose buffers never crossed the congestion noise
floor, which is the best possible outcome and must never be reported
as missing data. Nothing here treats "not satisfied" as a synonym for
"unmet": a finding is its own status, checked for on its own terms.

Every typed factory below takes ``unknown`` as a required keyword: this
repo prefers explicit failure over silent fallback, and a requirement that
quietly picked what missing or indeterminate data means would be exactly
such a fallback. ``scope`` is optional and defaults to ``None``, meaning
"placed": the report, section or chart list a requirement is put in
supplies it (see ``report.py``). The authoring helpers in ``authoring.py``
(``@requirement``, ``requires_tiers``) build on these and are what a report
author normally writes; ``custom()`` remains the low-level escape hatch.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import pandas as pd

if TYPE_CHECKING:
    from fabricgym._reporting.data.loaders import RunDataLoader
    from fabricgym._reporting.roles import RoleResolution

Scope = Literal["report", "section", "chart", "per_run"]
Quantifier = Literal["all", "any"]
Unknown = Literal["satisfied", "unmet"]


@dataclass(frozen=True)
class Outcome:
    """The result of checking one requirement.

    Three statuses, not two: ``"satisfied"`` and ``"unmet"`` are the
    familiar pass/fail pair, but ``"finding"`` is a third, distinct
    result — a stated conclusion (e.g. "buffers never exceeded the
    noise floor") that takes a chart's place in the report without
    being a gap. Callers must not fold ``"finding"`` into either of the
    other two: it is checked for on its own terms.

    Since: v1.0.0
    """

    status: Literal["satisfied", "finding", "unmet"]
    """``"satisfied"`` (the element renders), ``"unmet"`` (it is replaced by
    ``message``, or the report is refused at report scope) or ``"finding"``
    (``message`` renders in its place as a result, not a gap)."""
    message: str = ""
    """The reason, in a reader's words. For ``"unmet"`` and ``"finding"`` it is
    the text shown in the element's slot; ``""`` when there is nothing to add."""


# A reusable "nothing to report" outcome for typed factories' satisfied
# branches that have no extra detail to add.
SATISFIED = Outcome("satisfied")


@dataclass(frozen=True, kw_only=True)
class Requirement:
    """What a report declares its input runs must satisfy.

    Data plus one ``check`` callable, so ``statement`` can be listed
    and rendered (e.g. "what this report needs") without ever calling
    ``check``. ``scope`` says at what granularity the requirement is
    evaluated (a whole report, a section, one chart, or per individual
    run); ``quantifier`` says how a report-, section- or chart-scoped
    requirement combines its runs' results (``"all"`` must satisfy,
    ``"any"`` may). A ``per_run`` requirement, and a chart-scoped one on a
    chart in a ``per_fabric`` section, is judged run by run and never
    combined.
    ``kind`` says what ``check`` receives: a ``pd.DataFrame`` for
    ``"source"``, a ``RunDataLoader`` for ``"run"``, a
    ``roles.RoleResolution`` for ``"resolution"`` — a later evaluation
    task dispatches on this field alone, so it must always agree with
    what ``check`` actually expects. ``columns`` optionally names the
    columns a ``"source"``- or ``"resolution"``-kind requirement
    inspects, so a later task can also list *those* without running
    ``check``. ``binding`` names the source or role that shape is built
    from, and is required whenever ``kind`` is not ``"run"`` — a
    ``"run"``-kind check is handed the run itself and so needs none (see
    the module docstring for why it cannot be inferred instead).

    **``unknown`` is declarative only: nothing reads this field.** The
    evaluator never consults it, it is not rendered and it is not carried
    in the sidecar -- a policy takes effect solely because the factory
    that built the requirement captured it in ``check``'s closure and
    returns ``Outcome(unknown, ...)`` on its own indeterminate branch. The
    field is stored so the declared policy can be inspected next to the
    statement it governs, and the keyword is required at every factory so
    an author cannot write a requirement without deciding what absent or
    indeterminate data means. What it cannot do is override a ``check``
    that disagrees with it: a new requirement kind whose ``check`` returns
    ``Outcome("satisfied")`` for missing data is satisfied, whatever this
    field says. Apply the policy inside the closure, as every factory
    below does.

    ``scope`` is ``None`` until the requirement is *placed*: ``Report``,
    ``Section`` and ``Chart`` fill it from the list the requirement sits
    in (see ``report.py``), and ``SourceSpec`` refuses an unscoped one.
    ``unknown`` is ``None`` for a hand-written ``@requirement`` check,
    which decides its indeterminate cases in its own code.

    Since: v1.0.0
    """

    statement: str
    """What the requirement asks, as listed in the report's "what this report
    needs" panel and the sidecar; never computed by calling ``check``."""
    unknown: Unknown | None
    """The declared outcome for absent or indeterminate data, ``"satisfied"``
    or ``"unmet"``; ``None`` for a hand-written ``@requirement``. Informational
    only: ``check`` applies the policy, nothing reads this field."""
    check: Callable[[Any], Outcome]
    """Judges one run (or, for a run-set source, the whole set). Takes the
    shape ``kind`` names and returns an [Outcome][]; an exception it raises
    is reported as unmet against the element it judges."""
    scope: Scope | None = None
    """Where the requirement is judged: ``"report"``, ``"section"``,
    ``"chart"`` or ``"per_run"``. ``None`` until placed in a ``requires`` list,
    which fills it in; an explicit scope that list does not accept raises
    [PlacementConflictError][]."""
    quantifier: Quantifier = "all"
    """How per-run outcomes fold into one when the scope judges the run set
    as a whole: ``"all"`` runs must be satisfied, or ``"any"`` one run. Unused
    when outcomes stay per run (``"per_run"``, or a chart in a ``per_fabric``
    section)."""
    kind: Literal["source", "run", "resolution"] = "run"
    """What ``check`` receives: ``"run"`` the run's loader, ``"source"`` the
    built frame of ``binding`` (or ``None``), ``"resolution"`` the role
    resolution of ``binding``."""
    columns: tuple[str, ...] = ()
    """The columns a ``"source"``- or ``"resolution"``-kind check inspects,
    listed for display and for matching against a provider's columns; ``()``
    when it inspects none or the whole schema."""
    binding: str | None = None
    """The source or role whose frame or resolution ``check`` is handed.
    Required unless ``kind`` is ``"run"``; construction raises ``ValueError``
    without it."""

    def __post_init__(self) -> None:
        if self.kind != "run" and self.binding is None:
            raise ValueError(
                f"a {self.kind!r}-kind requirement must name the binding its "
                f"`check` reads; {self.statement!r} names none"
            )


class UnplacedRequirementError(ValueError):
    """Raised when a requirement that must carry a scope has none.

    Placement supplies scope for every report, section and chart list; a
    source's own ``requirements`` are not placed, so ``SourceSpec`` raises
    this for an unscoped one at construction rather than let it reach
    evaluation.

    Since: v1.0.0
    """


def source_available(
    binding: str,
    *,
    scope: Scope | None = None,
    unknown: Unknown,
    message: str | None = None,
) -> Requirement:
    """A named source (or role binding) produced data for this run.

    ``check`` receives the source's already-built frame, or ``None``
    when the source has nothing for this run (no eligible provider, or
    a provider whose builder returned no data) — that absence is not
    necessarily a failure, so it is judged by ``unknown``, not hardcoded
    to ``"unmet"``. An *empty* frame counts as no data too, judged the
    same way: this is the rule the report being ported already applied
    (``if df is None or df.empty``, at every one of its four render call
    sites), and a chart whose source legitimately produced zero rows must
    fall back to its placeholder exactly as one whose
    source produced nothing at all — a caller of this requirement
    should never have to care which flavour of "nothing" it got.

    Args:
        binding: The source's (or role's) qualified name.
        scope: Where the requirement is judged: ``"report"`` (unmet refuses
            the whole report), ``"section"``, ``"chart"``, or ``"per_run"``
            (judged run by run, so one fabric's slot degrades alone).
            ``None``, the usual choice, lets the list it is placed in supply
            it.
        unknown: Required. The outcome when the source has no frame, or an empty one, for the run: ``"unmet"`` treats
            that as a gap, ``"satisfied"`` lets it pass.
        message: Replaces both the satisfied and the unmet reason. Charts
            pass their placeholder text here, so the requirement and the
            empty slot say the same thing; ``None`` keeps the generic text.

    Since: v1.0.0
    """

    def check(frame: pd.DataFrame | None) -> Outcome:
        if frame is not None and not frame.empty:
            return Outcome("satisfied", message or f"source '{binding}' is available")
        return Outcome(unknown, message or f"source '{binding}' produced no data for this run")

    return Requirement(
        statement=f"source '{binding}' is available",
        scope=scope,
        unknown=unknown,
        check=check,
        kind="source",
        binding=binding,
    )


def columns_present(
    binding: str,
    columns: Sequence[str],
    *,
    scope: Scope | None = None,
    unknown: Unknown,
) -> Requirement:
    """Every column in ``columns`` is present on ``binding``'s frame.

    A ``"source"``-kind check may be handed ``None`` (the source had
    nothing for this run — see the module docstring), and with no frame
    at all there is no way to tell whether the columns are present. That
    is judged by ``unknown``, not assumed either way.

    Args:
        binding: The source's (or role's) qualified name.
        columns: The column names that must all be present. Any one missing
            is unmet regardless of ``unknown``.
        scope: Where the requirement is judged: ``"report"`` (unmet refuses
            the whole report), ``"section"``, ``"chart"``, or ``"per_run"``
            (judged run by run, so one fabric's slot degrades alone).
            ``None``, the usual choice, lets the list it is placed in supply
            it.
        unknown: Required. The outcome when the binding produced no frame to check against: ``"unmet"`` treats
            that as a gap, ``"satisfied"`` lets it pass.

    Since: v1.0.0
    """
    wanted = tuple(columns)

    def check(frame: pd.DataFrame | None) -> Outcome:
        if frame is None:
            return Outcome(unknown, f"'{binding}' produced no frame to check column(s) against")
        missing = [c for c in wanted if c not in frame.columns]
        if missing:
            return Outcome("unmet", f"'{binding}' is missing column(s) {missing} of {list(wanted)}")
        return SATISFIED

    return Requirement(
        statement=f"'{binding}' has column(s) {list(wanted)}",
        scope=scope,
        unknown=unknown,
        check=check,
        kind="source",
        columns=wanted,
        binding=binding,
    )


def values_present(
    binding: str,
    columns: Sequence[str],
    *,
    scope: Scope | None = None,
    unknown: Unknown,
) -> Requirement:
    """At least one of ``columns`` holds a value in some row of ``binding``'s frame.

    A chart over rows whose plotted columns are all null would draw empty
    axes with nothing to say why; this makes it a gap that names the
    columns. A missing column or a frame with no rows is left to
    ``columns_present`` and ``source_available``, which say that better.

    Args:
        binding: The source's (or role's) qualified name.
        columns: The plotted columns; satisfied when any one has a value.
        scope: Where the requirement is judged (see ``columns_present``).
        unknown: The outcome when the binding produced no frame at all.
    """
    wanted = tuple(columns)

    def check(frame: pd.DataFrame | None) -> Outcome:
        if frame is None:
            return Outcome(unknown, f"'{binding}' produced no frame to check column(s) against")
        if frame.empty or any(c not in frame.columns for c in wanted):
            return SATISFIED
        if all(frame[c].isna().all() for c in wanted):
            names = ", ".join(wanted)
            verb = "is" if len(wanted) == 1 else "are"
            return Outcome("unmet", f"No values to plot: {names} {verb} empty in every row.")
        return SATISFIED

    return Requirement(
        statement=f"'{binding}' has a value in column(s) {list(wanted)}",
        scope=scope,
        unknown=unknown,
        check=check,
        kind="source",
        columns=wanted,
        binding=binding,
    )


def schema_conforms(
    role_name: str,
    *,
    scope: Scope | None = None,
    unknown: Unknown,
) -> Requirement:
    """A role's resolved frame conforms to the role's own ``TableSchema``.

    Takes the role's *name*, not its ``RoleSpec`` — a requirement must be
    listable and explainable before any provider is in hand (a stated
    design goal of this module), and a later task derives requirements
    from what a chart binds to, which is a role name, not a looked-up
    spec. Requiring a ``RoleSpec`` here would force that derivation to
    hit the role registry just to produce a listing, raising
    ``UnknownRoleError`` for any role whose publisher plugin isn't
    installed — precisely the case where seeing the requirement listed
    matters most. Taking the name defers every registry question to
    evaluation time, where a missing role degrades through this
    module's machinery instead of killing the listing outright.

    Consumes the ``RoleResolution`` that ``roles.resolve_role`` already
    computed, rather than re-validating a frame itself — there is
    exactly one place that decides what conformance means (the
    resolution validates the *adapted* frame; a second, independent
    re-validation here could silently drift from it), and only the
    resolution carries the one piece of information a bare frame
    cannot: whether a broken adapter, not absent data, is why there is
    nothing to check. ``check`` distinguishes three states, in order:

    - ``resolution.adapter_error`` set: the role's own adapter raised.
      Always unmet, regardless of ``unknown`` — a broken adapter is a
      definite defect, never an ambiguous absence, and must not be
      reported as merely missing data.
    - ``resolution.frame is None`` (no adapter error): no eligible
      source claimed the role, or its builder produced nothing for
      this run. There is no frame to check conformance against, so
      this is judged by ``unknown`` rather than assumed to conform.
      (Whether an altogether-missing source belongs to this
      requirement or to ``source_available`` is a real question;
      either way, silently reporting "satisfied" for a role with no
      data at all would be worse, so this requirement claims the
      ambiguity through its own ``unknown`` policy instead.)
    - ``resolution.violations`` non-empty: the frame was built, adapted
      (if any), and validated, but drifted from the role's schema —
      unmet, naming the violations.
    - Otherwise: satisfied.

    Args:
        role_name: The role's qualified name; looked up only at evaluation.
        scope: Where the requirement is judged: ``"report"`` (unmet refuses
            the whole report), ``"section"``, ``"chart"``, or ``"per_run"``
            (judged run by run, so one fabric's slot degrades alone).
            ``None``, the usual choice, lets the list it is placed in supply
            it.
        unknown: Required. The outcome when no source produced a frame for the role: ``"unmet"`` treats
            that as a gap, ``"satisfied"`` lets it pass.
            A crashed adapter or a schema violation is unmet either way.

    Since: v1.0.0
    """

    def check(resolution: RoleResolution) -> Outcome:
        if resolution.adapter_error is not None:
            return Outcome(
                "unmet", f"role '{role_name}' adapter failed: {resolution.adapter_error}"
            )
        if resolution.frame is None:
            return Outcome(unknown, f"role '{role_name}' has no data to check conformance against")
        if resolution.violations:
            detail = "; ".join(v.detail for v in resolution.violations)
            return Outcome("unmet", f"role '{role_name}' schema violations: {detail}")
        return Outcome("satisfied", f"role '{role_name}' conforms to its schema")

    return Requirement(
        statement=f"role '{role_name}' conforms to its schema",
        scope=scope,
        unknown=unknown,
        check=check,
        kind="resolution",
        binding=role_name,
        # Deliberately empty, not the role's column list: `columns` exists
        # so a later task can intersect a *provider's own* column list
        # against what one chart touches, which doesn't apply here -- a
        # role's schema defines its columns wholesale, and the resolution
        # this requirement inspects has already validated all of them.
        columns=(),
    )


def topology_tiers(
    min_tiers: int,
    *,
    scope: Scope | None = None,
    quantifier: Quantifier,
    unknown: Unknown,
    message: str | None = None,
) -> Requirement:
    """The fabric has at least ``min_tiers`` switch tiers.

    Counts tiers with ``RunDataLoader.tier_count()``: a two-tier fabric
    meets ``2`` and not ``3``. ``None`` (no topology artifact to read tiers
    from) is judged by ``unknown`` instead of guessed.

    ``message`` replaces the **unmet** reason only, and exists because
    that reason is the sentence a reader sees in place of the element:
    "there are no leaf-to-spine uplinks to aggregate" says why *that
    chart* cannot render, which the mechanical default cannot. The
    satisfied and unknown texts are deliberately not parametrized —
    neither is rendered in an element's slot, and the unknown one
    describes a different situation (no topology artifact) that a
    caller's single-tier wording would misdescribe. Mirrors
    ``source_available``'s ``message``, which exists for the same reason.

    Args:
        min_tiers: The fewest switch tiers allowed, 1 or more.
        scope: Where the requirement is judged: ``"report"`` (unmet refuses
            the whole report), ``"section"``, ``"chart"``, or ``"per_run"``
            (judged run by run, so one fabric's slot degrades alone).
            ``None``, the usual choice, lets the list it is placed in supply
            it.
        quantifier: Required. ``"all"`` runs must have enough tiers, or
            ``"any"`` one, when outcomes are folded over the run set.
        unknown: Required. The outcome when a run has no topology artifact to read tiers from: ``"unmet"`` treats
            that as a gap, ``"satisfied"`` lets it pass.
        message: The unmet reason shown in the element's place; ``None``
            keeps "fabric is single-tier; at least N required" (or "has K
            tiers").

    Raises:
        ValueError: ``min_tiers`` is below 1.

    Since: v1.0.0
    """
    if min_tiers < 1:
        raise ValueError(f"min_tiers must be at least 1, got {min_tiers}")

    def check(loader: RunDataLoader) -> Outcome:
        count = loader.tier_count()
        if count is not None:
            has = "is single-tier" if count == 1 else f"has {count} tiers"
            if count < min_tiers:
                return Outcome("unmet", message or f"fabric {has}; at least {min_tiers} required")
            return Outcome("satisfied", f"fabric {has} ({min_tiers} required)")
        return Outcome(
            unknown, f"tier count is unknown (no topology artifact); {min_tiers} required"
        )

    return Requirement(
        statement=f"fabric has at least {min_tiers} switch tiers",
        scope=scope,
        unknown=unknown,
        check=check,
        quantifier=quantifier,
        kind="run",
    )


def sweep_varies(
    dimension: str,
    *,
    scope: Scope | None = None,
    unknown: Unknown,
) -> Requirement:
    """The run's sweep actually varies ``dimension`` (e.g. message size).

    Reads ``loader.sweep_results()``: no sweep entries at all is judged
    by ``unknown`` (nothing to assess variation from); one or zero
    distinct non-null values for ``dimension`` is unmet (there is
    nothing to plot a variation across); two or more is satisfied.

    Args:
        dimension: The key read from each sweep result entry, such as a
            message-size field. Values are compared as strings.
        scope: Where the requirement is judged: ``"report"`` (unmet refuses
            the whole report), ``"section"``, ``"chart"``, or ``"per_run"``
            (judged run by run, so one fabric's slot degrades alone).
            ``None``, the usual choice, lets the list it is placed in supply
            it.
        unknown: Required. The outcome when the run has no sweep results at all: ``"unmet"`` treats
            that as a gap, ``"satisfied"`` lets it pass.

    Since: v1.0.0
    """

    def check(loader: RunDataLoader) -> Outcome:
        sweep = loader.sweep_results()
        if not sweep:
            return Outcome(unknown, f"no sweep_results available to assess '{dimension}'")
        seen: list[Any] = [r.get(dimension) for r in sweep if r.get(dimension) is not None]
        values = sorted({str(v) for v in seen})
        if len(values) <= 1:
            return Outcome("unmet", f"sweep does not vary along '{dimension}' (value(s): {values})")
        return Outcome("satisfied", f"sweep varies along '{dimension}' ({len(values)} values)")

    return Requirement(
        statement=f"sweep varies along '{dimension}'",
        scope=scope,
        unknown=unknown,
        check=check,
        kind="run",
    )


def shared_workload() -> Requirement:
    """Every run in the report declares the same workload tag.

    Unlike the other factories, this one takes no arguments: its scope
    (``"report"``, since comparability is a whole-report property, not
    a per-chart one) and quantifier (``"all"``, every run must agree)
    are fixed by what "comparable" means here, not caller-configurable.
    Its ``unknown`` policy is likewise fixed rather than exposed: a run
    with no workload tag at all cannot be asserted comparable to
    anything, so it is ``"unmet"`` — following this repo's preference
    for explicit failure over silently assuming comparability.

    Since: v1.0.0
    """

    def check(loader: RunDataLoader) -> Outcome:
        workload = (loader.manifest().get("tags") or {}).get("workload")
        if workload:
            return Outcome("satisfied", f"workload tag: {workload}")
        return Outcome("unmet", "no workload tag in manifest; cannot establish comparability")

    return Requirement(
        statement="all runs share the same workload tag",
        scope="report",
        unknown="unmet",
        check=check,
        quantifier="all",
        kind="run",
    )


def custom(
    statement: str,
    check: Callable[[Any], Outcome],
    *,
    scope: Scope | None = None,
    unknown: Unknown,
    kind: Literal["source", "run", "resolution"],
    quantifier: Quantifier = "all",
    columns: tuple[str, ...] = (),
    binding: str | None = None,
) -> Requirement:
    """The escape hatch for a predicate the typed factories don't cover.

    Carries its own ``statement`` so a hand-written check still lists
    and renders like a typed requirement, without ever being called
    just to describe itself.

    ``binding`` is optional here only because the common escape-hatch
    case is a ``"run"``-kind predicate, which needs none. A
    ``"source"``- or ``"resolution"``-kind ``custom()`` without one is
    rejected at construction by ``Requirement.__post_init__``, rather
    than accepted and then found unresolvable at evaluation time.

    ``quantifier`` defaults to ``"all"``, matching the dataclass, but is
    exposed rather than pinned: ``"any"`` — satisfied when at least one run
    satisfies — is the reading that reproduces the ported section-level
    collapse, so a hand-written section requirement must be able to say it
    without dropping down to constructing ``Requirement`` directly.

    Args:
        statement: What the requirement asks, as listed and rendered.
        check: The predicate. Takes the shape ``kind`` names and returns an
            [Outcome][]; it must apply ``unknown`` itself.
        scope: Where the requirement is judged: ``"report"`` (unmet refuses
            the whole report), ``"section"``, ``"chart"``, or ``"per_run"``
            (judged run by run, so one fabric's slot degrades alone).
            ``None``, the usual choice, lets the list it is placed in supply
            it.
        unknown: Required. The policy ``check`` applies to absent or
            indeterminate data, recorded for inspection only.
        kind: Required. What ``check`` receives: ``"run"`` (the run's
            loader), ``"source"`` (the built frame of ``binding``, or
            ``None``) or ``"resolution"`` (the role resolution of ``binding``).
        quantifier: ``"all"`` or ``"any"`` run must be satisfied when outcomes
            are folded over the run set.
        columns: The columns ``check`` inspects, for listing only.
        binding: The source or role ``check`` reads. Required unless ``kind``
            is ``"run"``.

    Raises:
        ValueError: ``kind`` is not ``"run"`` and ``binding`` is ``None``.

    Since: v1.0.0
    """
    return Requirement(
        statement=statement,
        scope=scope,
        unknown=unknown,
        check=check,
        quantifier=quantifier,
        kind=kind,
        columns=columns,
        binding=binding,
    )
