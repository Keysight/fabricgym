"""Acceptance criteria: the thresholds a report judges its runs against.

A criterion is not a requirement (see ``requirements.py``): a requirement
gates whether a report can validly be generated over a run at all, while a
criterion judges the *outcome* once that gate has already passed.
Evaluating one therefore produces three distinct outcomes, not two --
``"pass"``, ``"fail"``, and ``"unevaluable"`` -- because a criterion whose
input never arrived (no frame, or a frame missing the column it reads) is
not a fabric defect. Folding "no data" into "fail" would make a report
claim a fabric failed when in truth nobody measured it; folding it into
"pass" would be just as wrong the other way. Keeping ``"unevaluable"`` a
first-class status, with its own reason, is what keeps those two failure
modes apart.

A criterion declares the value it reads (``FromRole`` or ``FromSource``,
naming a column and an aggregation) and the bound that value must satisfy
(``Equals``, ``AtMost``, ``AtLeast``, ``Below``, ``Above`` -- each carrying
its own ``.statement()`` text). That text exists so a report's rendered
claim and a caller's programmatic assertion read the same bound: the
threshold is declared exactly once, here, rather than once in prose and
again in whatever checks a caller writes against the run.

A column that exists but was never populated -- present, entirely null --
is unevaluable regardless of which aggregation the criterion names.
``sum`` and ``count`` both have a defined value over such a column (``0``
and ``0``, respectively), but that value is a convention about empty
input, not a measurement: a run whose retransmission counter silently
never recorded a sample must not read the same as a run that recorded
zero retransmissions. Making that verdict depend on the choice of ``agg``
-- ``"pass"`` for ``sum``, ``"unevaluable"`` for ``mean`` -- would be an
artifact of that convention leaking through, not a considered semantic,
and an absent measurement must never be reported as a favourable one; see
the three-outcomes rule above.

``evaluate_criteria`` takes a ``resolver`` callable rather than a run
directory directly, so this module is testable without a real run on disk.
A later task supplies the resolver that actually calls
``roles.resolve_role`` or looks a name up in a ``sources.SourceRegistry``
against a run's loader; here, ``resolver(value, run)`` is the entire
contract those will have to satisfy -- the criterion's ``Value``, not just
its binding name, because the name alone cannot say whether a role or a
source is meant (see ``Resolver``). Neither the resolver nor the
aggregation is trusted not to raise: a criterion whose resolver or column
misbehaves is caught and reported as ``unevaluable``, scoped to the
criterion (and, where possible, the run) it happened on, so one broken
criterion in a report's list never costs every other criterion its
verdict.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from types import NotImplementedType
from typing import Literal

import pandas as pd

Agg = Literal["sum", "mean", "max", "min", "count"]
Status = Literal["pass", "fail", "unevaluable"]


@dataclass(frozen=True)
class FromRole:
    """Read ``column`` off the frame a role resolves to, aggregated by ``agg``.

    The criterion value for a role binding: the frame is whatever installed
    source claims the role, after its adapter runs. ``RoleHandle.column(...)``
    and its aggregation methods build one; write it by hand only with
    ``Criterion(value=..., bound=...)``.

    Since: v1.0.0
    """

    role: str
    """The role's qualified name."""
    column: str
    """The column read off the role's frame. Not checked when built; a
    missing column makes the criterion ``"unevaluable"``."""
    agg: Agg
    """How the column becomes one number: ``"sum"``, ``"mean"``, ``"max"``,
    ``"min"`` or ``"count"`` (non-null values). An all-null column is
    unevaluable whichever is chosen."""

    @property
    def binding(self) -> str:
        return self.role


@dataclass(frozen=True)
class FromSource:
    """Read ``column`` off a named source's frame, aggregated by ``agg``.

    The criterion value for a source binding. ``SOURCE.column_name`` on a
    [SourceHandle][] and its aggregation methods build one, with the column
    checked against the source's declared columns.

    Since: v1.0.0
    """

    source: str
    """The source's qualified name."""
    column: str
    """The column read off the source's frame."""
    agg: Agg
    """How the column becomes one number, as for [FromRole][]."""

    @property
    def binding(self) -> str:
        return self.source


Value = FromRole | FromSource

# Resolves one criterion's `Value` against one run to that run's
# already-built frame, or `None` when it produced nothing for that run.
# Mirrors the shape `roles.resolve_role` and `sources.SourceRegistry`
# ultimately supply, without requiring either here -- see the module
# docstring.
#
# Takes the `Value` rather than its `binding` string on purpose. A name
# alone does not say which registry it belongs to, and a source and a role
# are explicitly allowed to share a stem, so a report may hold a `FromRole`
# and a `FromSource` on one name. Handed only the name, a resolver cannot
# tell those apart and must serve both from one frame -- yielding a real
# number computed from the wrong table, which is worse than any error. The
# `Value` carries the binding *and* the kind, by its type, so the
# distinction cannot be lost in the call.
Resolver = Callable[[Value, str], pd.DataFrame | None]


@dataclass(frozen=True)
class Equals:
    """The measured value equals ``value`` exactly.

    The only bound ``Aggregate`` comparisons cannot build: write it as
    ``Criterion(id, statement, value=..., bound=Equals(0))``. Suited to counts
    such as retransmissions, where the measurement is an exact integer.

    Since: v1.0.0
    """

    value: float
    """The exact value the measurement must equal, compared with ``==``. Every
    aggregation yields a float, so a non-integer bound rarely matches."""

    def satisfied(self, v: float) -> bool:
        """Whether the measured ``v`` is equal to ``value``."""
        return v == self.value

    def statement(self) -> str:
        """The bound as the report shows it: ``"= <value>"``, the number as written."""
        return f"= {self.value}"


@dataclass(frozen=True)
class AtMost:
    """The measured value is at most ``value`` (an inclusive upper bound).

    Built by ``aggregate <= n``. The usual bound for a cost such as
    latency or drops, where a measurement equal to the limit still passes.

    Since: v1.0.0
    """

    value: float
    """The largest value that passes."""

    def satisfied(self, v: float) -> bool:
        """Whether the measured ``v`` is at most ``value``."""
        return v <= self.value

    def statement(self) -> str:
        """The bound as the report shows it: ``"<= <value>"``, the number as written."""
        return f"<= {self.value}"


@dataclass(frozen=True)
class AtLeast:
    """The measured value is at least ``value`` (an inclusive lower bound).

    Built by ``aggregate >= n``. The usual bound for a rate such as
    bandwidth, where a measurement equal to the target still passes.

    Since: v1.0.0
    """

    value: float
    """The smallest value that passes."""

    def satisfied(self, v: float) -> bool:
        """Whether the measured ``v`` is at least ``value``."""
        return v >= self.value

    def statement(self) -> str:
        """The bound as the report shows it: ``">= <value>"``, the number as written."""
        return f">= {self.value}"


@dataclass(frozen=True)
class Below:
    """The measured value is strictly below ``value``.

    Built by ``aggregate < n``. Use it over [AtMost][] when the limit
    itself must fail.

    Since: v1.0.0
    """

    value: float
    """The value the measurement must stay under; equal to it fails."""

    def satisfied(self, v: float) -> bool:
        """Whether the measured ``v`` is below ``value``."""
        return v < self.value

    def statement(self) -> str:
        """The bound as the report shows it: ``"< <value>"``, the number as written."""
        return f"< {self.value}"


@dataclass(frozen=True)
class Above:
    """The measured value is strictly above ``value``.

    Built by ``aggregate > n``. Use it over [AtLeast][] when the limit
    itself must fail, as in ``> 0.0`` to require a non-zero measurement.

    Since: v1.0.0
    """

    value: float
    """The value the measurement must exceed; equal to it fails."""

    def satisfied(self, v: float) -> bool:
        """Whether the measured ``v`` is above ``value``."""
        return v > self.value

    def statement(self) -> str:
        """The bound as the report shows it: ``"> <value>"``, the number as written."""
        return f"> {self.value}"


Bound = Equals | AtMost | AtLeast | Below | Above

_NO_TRUTH_VALUE = (
    "a criterion comparison is evaluated later, against each run, so it has "
    "no truth value now -- pass it to Criterion(...). A chained comparison "
    "such as `0 < x < 10` is two criteria."
)


def _number(other: object) -> int | float | None:
    """``other`` if it is a real number, else ``None`` (``bool`` is not one here)."""
    if isinstance(other, bool) or not isinstance(other, int | float):
        return None
    return other


@dataclass(frozen=True)
class Comparison:
    """A value and the bound it must meet, built by comparing an ``Aggregate``.

    The third positional argument of [Criterion][]; it holds no verdict of
    its own and refuses to be used as a bool, so ``if SOURCE.x.min() > 0``
    and a chained ``0 < x < 10`` raise ``TypeError`` instead of quietly
    evaluating to something.

    Since: v1.0.0
    """

    value: Value
    """What is measured: a column, read off one binding, aggregated one way."""
    bound: Bound
    """The bound the comparison operator chose, holding the number as written."""

    def __bool__(self) -> bool:
        raise TypeError(_NO_TRUTH_VALUE)


@dataclass(frozen=True)
class Aggregate:
    """A column read one way, waiting to be compared: ``PFC_TOTALS.pause_frames.sum()``.

    Comparing it builds a ``Comparison`` rather than a bool; the number is
    kept exactly as written, so ``<= 0.0`` still reads "<= 0.0" wherever the
    bound is shown. ``==`` is deliberately not overloaded: equality is
    written ``bound=Equals(...)``, and ``Criterion`` rejects the plain bool
    ``==`` returns.

    Since: v1.0.0
    """

    value: Value
    """The column, binding and aggregation the comparison will measure."""

    def _compare(
        self, other: object, bound: Callable[[int | float], Bound]
    ) -> Comparison | NotImplementedType:
        number = _number(other)
        if number is None:
            return NotImplemented  # type: ignore[no-any-return]
        bound_instance: Bound = bound(number)
        return Comparison(value=self.value, bound=bound_instance)

    def __ge__(self, other: object) -> Comparison | NotImplementedType:
        return self._compare(other, AtLeast)

    def __gt__(self, other: object) -> Comparison | NotImplementedType:
        return self._compare(other, Above)

    def __le__(self, other: object) -> Comparison | NotImplementedType:
        return self._compare(other, AtMost)

    def __lt__(self, other: object) -> Comparison | NotImplementedType:
        return self._compare(other, Below)

    def __bool__(self) -> bool:
        raise TypeError(_NO_TRUTH_VALUE)


class DuplicateCriterionError(ValueError):
    """Raised when two criteria passed to ``evaluate_criteria`` share an ``id``.

    A later task renders results keyed by ``id``; two criteria sharing one
    is an authoring conflict with no safe default -- deduping would
    silently drop one criterion's verdict, and passing both through would
    just move the same collision into whatever renders by ``id`` next.
    Mirrors ``roles.AmbiguousRoleError``, which raises for the same shape
    of conflict: two equally valid claims to one name, with nothing here
    entitled to pick a winner.
    """


@dataclass(frozen=True, init=False)
class Criterion:
    """A judgment a report makes about its runs: a value, read one way,
    held against one bound.

    ``per_run`` defaults to ``True``: a report comparing several fabrics is
    useless if a verdict says "failed" without saying which one, so the
    default produces one result per run, each naming its run. Setting it
    ``False`` opts into the opposite reading -- one verdict spanning the
    whole run set at once (e.g. "total retransmissions across every run in
    this comparison") -- and that verdict names no single run, because it
    is not about any one run.

    Written as ``Criterion(id, statement, SOURCE.column.min() >= 5)``, or at
    the low level as ``Criterion(id=..., statement=..., value=..., bound=...)``
    -- the form ``Equals`` and hand-built ``FromRole`` values need. Both
    store the same ``value`` and ``bound``.

    Since: v1.0.0
    """

    id: str
    """Unique within the report: results, the sidecar and the page are keyed
    by it, and a duplicate raises ``DuplicateCriterionError`` at evaluation."""
    statement: str
    """The claim in words, as the acceptance summary shows it beside the bound."""
    value: Value
    """What is measured: [FromSource][] or [FromRole][]."""
    bound: Bound
    """What the measured value must satisfy for ``"pass"``."""
    per_run: bool = True
    """``True`` gives one verdict per run, naming it; ``False`` one verdict
    over every run's column pooled together, with no run named, unevaluable
    if any run lacks the data."""

    def __init__(
        self,
        id: str,
        statement: str,
        test: Comparison | None = None,
        *,
        value: Value | None = None,
        bound: Bound | None = None,
        per_run: bool = True,
    ) -> None:
        if test is not None:
            if value is not None or bound is not None:
                raise TypeError(f"criterion {id!r}: pass a comparison or value=/bound=, not both")
            if not isinstance(test, Comparison):
                raise TypeError(
                    f"criterion {id!r}: expected a comparison such as "
                    f"`PFC_TOTALS.pause_frames.sum() <= 0.0`, got {type(test).__name__}; "
                    "only <, <=, > and >= build one (write equality as bound=Equals(...))"
                )
            value, bound = test.value, test.bound
        elif value is None or bound is None:
            raise TypeError(f"criterion {id!r}: pass a comparison, or both value= and bound=")
        object.__setattr__(self, "id", id)
        object.__setattr__(self, "statement", statement)
        object.__setattr__(self, "value", value)
        object.__setattr__(self, "bound", bound)
        object.__setattr__(self, "per_run", per_run)


@dataclass(frozen=True, kw_only=True)
class CriterionResult:
    """One criterion's verdict: pass, fail, or unevaluable -- never folded
    into a two-way pass/fail (see the module docstring). ``run`` is
    ``None`` exactly when the criterion that produced this result had
    ``per_run=False``.
    """

    id: str
    statement: str
    run: str | None
    value: float | None
    bound_statement: str
    status: Status
    reason: str = ""


def _aggregate(series: pd.Series, agg: Agg) -> float:
    if agg == "sum":
        return float(series.sum())
    if agg == "mean":
        return float(series.mean())
    if agg == "max":
        return float(series.max())
    if agg == "min":
        return float(series.min())
    return float(series.count())


def _resolve_series(
    value: Value, frame: pd.DataFrame | None, *, run: str
) -> tuple[pd.Series | None, str]:
    """The column ``value`` names, off ``frame``, or a reason it cannot be read.

    A ``None`` frame and an *empty* one are treated alike -- the same rule
    ``requirements.source_available`` already applies to a source with
    nothing to hand over: a source that legitimately produced zero rows
    must degrade exactly like one that produced no frame at all, not be
    read as a real (and coincidentally zero) measurement. A column that
    exists but holds no non-null values gets the same treatment, for the
    same reason: it is not data to measure, whatever aggregation is about
    to be applied to it (see the module docstring on why this must not
    depend on ``agg``).
    """
    binding = value.binding
    if frame is None or frame.empty:
        return None, f"'{binding}' produced no data for run '{run}'"
    if value.column not in frame.columns:
        return None, f"'{binding}' is missing column '{value.column}' for run '{run}'"
    series = frame[value.column]
    if series.notna().sum() == 0:
        return None, (
            f"'{binding}' column '{value.column}' exists but holds no values for run '{run}'"
        )
    return series, ""


def _measure(value: Value, frame: pd.DataFrame | None, *, run: str) -> tuple[float | None, str]:
    """Read and aggregate ``value`` off ``frame``, or say why it can't be.

    Never raises: an unevaluable measurement is data, returned as a
    ``(None, reason)`` pair, not an exception. Beyond a missing frame,
    column, or all-null column (see ``_resolve_series``), a column whose
    values ``agg`` cannot make sense of at all -- non-numeric data handed
    to ``sum``/``mean``/``max``/``min`` -- is caught here rather than
    allowed to propagate: a badly-typed column is exactly the kind of
    surprise this module exists to turn into a reason, not a crash.
    """
    series, reason = _resolve_series(value, frame, run=run)
    if series is None:
        return None, reason
    try:
        measured = _aggregate(series, value.agg)
    except Exception as exc:
        return None, (
            f"'{value.binding}' column '{value.column}' could not be aggregated "
            f"with '{value.agg}': {exc}"
        )
    if math.isnan(measured):
        # Defensive: `_resolve_series` already rejects an all-null column, so
        # a defined aggregation should never come back NaN. Kept as a second
        # line of defence rather than trusted away, since a NaN compared
        # against a bound would silently read as a real (and wrong) verdict.
        return None, (
            f"'{value.binding}' column '{value.column}' has no non-null "
            f"values to aggregate with '{value.agg}'"
        )
    return measured, ""


def _result(
    criterion: Criterion, *, run: str | None, measured: float | None, reason: str
) -> CriterionResult:
    bound_statement = criterion.bound.statement()
    if reason:
        return CriterionResult(
            id=criterion.id,
            statement=criterion.statement,
            run=run,
            value=None,
            bound_statement=bound_statement,
            status="unevaluable",
            reason=reason,
        )
    assert measured is not None  # reason is empty only when a measurement exists
    status: Status = "pass" if criterion.bound.satisfied(measured) else "fail"
    return CriterionResult(
        id=criterion.id,
        statement=criterion.statement,
        run=run,
        value=measured,
        bound_statement=bound_statement,
        status=status,
    )


def _evaluate_per_run(
    criterion: Criterion, runs: Sequence[str], resolver: Resolver
) -> list[CriterionResult]:
    results = []
    for run in runs:
        try:
            frame = resolver(criterion.value, run)
            measured, reason = _measure(criterion.value, frame, run=run)
        except Exception as exc:
            # A resolver is caller-supplied code, same as a role's adapter
            # (see `roles.RoleResolution.adapter_error`) -- it can be wrong
            # in ways that raise, and that failure must stay scoped to this
            # one run rather than costing every other run its verdict.
            measured, reason = (
                None,
                (f"criterion '{criterion.id}' could not be evaluated for run '{run}': {exc}"),
            )
        results.append(_result(criterion, run=run, measured=measured, reason=reason))
    return results


def _evaluate_aggregate(
    criterion: Criterion, runs: Sequence[str], resolver: Resolver
) -> CriterionResult:
    """One verdict spanning ``runs``: every run's column, pooled, then
    aggregated once -- not an aggregate of each run's own aggregate.

    If any run in the set fails to produce a usable frame, column, or
    non-null value, the whole verdict is unevaluable: a "total across the
    run set" that silently dropped a run it couldn't read from is not a
    true total, and reporting one anyway would misrepresent exactly the
    run(s) it left out. This falls out of reusing ``_resolve_series`` per
    run here too: an all-null run is rejected at the same point a missing
    frame or column would be, so the same all-or-nothing rule covers all
    three.
    """
    try:
        return _evaluate_aggregate_unguarded(criterion, runs, resolver)
    except Exception as exc:
        return _result(
            criterion,
            run=None,
            measured=None,
            reason=f"criterion '{criterion.id}' could not be evaluated: {exc}",
        )


def _evaluate_aggregate_unguarded(
    criterion: Criterion, runs: Sequence[str], resolver: Resolver
) -> CriterionResult:
    if not runs:
        return _result(criterion, run=None, measured=None, reason="no runs to evaluate")
    value = criterion.value
    series_list: list[pd.Series] = []
    for run in runs:
        frame = resolver(value, run)
        series, reason = _resolve_series(value, frame, run=run)
        if series is None:
            return _result(criterion, run=None, measured=None, reason=reason)
        series_list.append(series)
    combined = pd.concat(series_list, ignore_index=True)
    measured = _aggregate(combined, value.agg)
    if math.isnan(measured):
        # Defensive, as in `_measure`: every per-run series was already
        # confirmed non-empty of non-null values above, so this should be
        # unreachable -- but an unguarded NaN reaching a bound comparison
        # is exactly the failure mode this module exists to prevent.
        return _result(
            criterion,
            run=None,
            measured=None,
            reason=(
                f"'{value.binding}' column '{value.column}' has no non-null "
                f"values to aggregate with '{value.agg}' across the run set"
            ),
        )
    return _result(criterion, run=None, measured=measured, reason="")


def evaluate_criteria(
    criteria: Sequence[Criterion], runs: Sequence[str], *, resolver: Resolver
) -> list[CriterionResult]:
    """Evaluate every criterion in ``criteria`` against ``runs``.

    Each ``per_run=True`` criterion (the default) yields one
    ``CriterionResult`` per run in ``runs``, each naming its run.
    ``per_run=False`` yields exactly one result spanning the whole run
    set, with ``run=None``. ``resolver`` is called as
    ``resolver(value, run)`` for each ``(value, run)`` pair a criterion's
    ``value`` and the run set require; it stands in for whatever a later
    task wires to ``roles.resolve_role`` or ``sources.SourceRegistry``
    against a real run loader. It receives the whole ``Value`` rather than
    its binding name so that two criteria on one name with different kinds
    cannot be served from one frame -- see ``Resolver``.

    Raises ``DuplicateCriterionError`` if two criteria in ``criteria``
    share an ``id`` -- an authoring conflict, not a per-run outcome, so it
    is raised rather than folded into any ``CriterionResult`` (see that
    error's docstring). Beyond that check, no single criterion's failure
    -- whether a bad column or a resolver that raises -- can prevent the
    others in ``criteria`` from producing their own verdicts.
    """
    seen_ids: set[str] = set()
    for criterion in criteria:
        if criterion.id in seen_ids:
            raise DuplicateCriterionError(
                f"criterion id {criterion.id!r} is used by more than one criterion"
            )
        seen_ids.add(criterion.id)

    results: list[CriterionResult] = []
    for criterion in criteria:
        if criterion.per_run:
            results.extend(_evaluate_per_run(criterion, runs, resolver))
        else:
            results.append(_evaluate_aggregate(criterion, runs, resolver))
    return results
