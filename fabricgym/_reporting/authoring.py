"""Authoring helpers: what a report author writes for a hand-written check.

``@requirement("statement")`` turns a small function into a ``Requirement``.
The function receives a ``RunView`` and returns nothing when the run passes,
or ``refuse(...)``, ``finding(...)`` or ``ok(...)``. Scope is not written
here: it comes from the list the requirement is placed in (see
``report.py``). ``any_run`` is the one quantifier an author writes;
``requires_tiers`` is ``topology_tiers`` with the policy every report uses.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Any

from fabricgym._reporting.requirements import Outcome, Requirement, topology_tiers

if TYPE_CHECKING:
    from fabricgym._reporting.data.loaders import RunDataLoader

_MISSING = object()

Path = str | tuple[str, ...]


class ManifestView:
    """Read-only dotted access to a run's manifest.

    ``get`` returns ``default`` when any step is missing, is ``None``, or
    is not a mapping. ``has`` is true when the final key is present, even
    holding ``None`` -- the difference between "never recorded" and
    "recorded as empty". A tuple path reaches keys that contain dots.

    Since: v1.0.0
    """

    def __init__(self, data: Mapping[str, Any]) -> None:
        self._data = data

    def _walk(self, path: Path) -> Any:
        keys = tuple(path.split(".")) if isinstance(path, str) else path
        node: Any = self._data
        for key in keys:
            if not isinstance(node, Mapping) or key not in node:
                return _MISSING
            node = node[key]
        return node

    def get(self, path: Path, default: Any = None) -> Any:
        """The value at ``path``, or ``default`` when it is absent or ``None``.

        Args:
            path: A dotted path such as ``"metrics.type"``, or a tuple of keys
                when a key itself contains a dot.
            default: Returned when any step along ``path`` is missing or is not
                a mapping, or when the final value is ``None``.
        """
        value = self._walk(path)
        return default if value is _MISSING or value is None else value

    def has(self, path: Path) -> bool:
        """Whether the final key of ``path`` is present, even if it holds ``None``.

        Use it to tell a field the run never recorded (an older manifest) from
        one recorded empty; ``get`` cannot, since it maps both to ``default``.

        Args:
            path: A dotted path, or a tuple of keys, as for ``get``.
        """
        return self._walk(path) is not _MISSING


@dataclass(frozen=True)
class RunView:
    """What a hand-written check receives: the run's manifest, and its loader.

    A function decorated with [`@requirement`][fabricgym.reporting.requirement]
    is called once per run with one of these. ``manifest`` covers the common
    case, a question about what the run recorded; ``loader`` reaches the run's
    artifacts (sweep results, topology, timeseries) when the manifest is not
    enough. The manifest is read once per view and cached.

    Since: v1.0.0
    """

    loader: RunDataLoader
    """The run's data loader, for checks that need artifacts beyond the manifest."""

    @cached_property
    def manifest(self) -> ManifestView:
        return ManifestView(self.loader.manifest())


def ok(message: str) -> Outcome:
    """Satisfied, with a reason worth stating.

    Returning nothing from a check already means satisfied, with the
    requirement's statement as the reason; return ``ok`` only when the run
    passed for a reason the statement does not say.

    Args:
        message: Why the run satisfies the requirement.

    Since: v1.0.0
    """
    return Outcome("satisfied", message)


def refuse(message: str) -> Outcome:
    """Unmet: refuses the report at report scope, replaces the element below it.

    Where the requirement is placed decides the effect: in ``Report.requires``
    an unmet outcome stops generation with [ReportRefused][]; in a section's
    or chart's ``requires`` the message renders in that element's slot and is
    listed as a coverage gap.

    Args:
        message: The sentence a reader sees: what is wrong with the run and,
            where it helps, what would fix it.

    Since: v1.0.0
    """
    return Outcome("unmet", message)


def finding(message: str) -> Outcome:
    """A stated result that takes the element's place without being a gap.

    Use it when the run is fine but the element has nothing to show for a
    reason that is itself the answer, such as buffers that never crossed the
    noise floor. A finding is listed under the acceptance summary, never
    among the gaps, and it never refuses the report.

    Args:
        message: The result, stated as the reader should read it.

    Since: v1.0.0
    """
    return Outcome("finding", message)


Check = Callable[[RunView], Outcome | None]


def requirement(statement: str) -> Callable[[Check], Requirement]:
    """Decorate a check into an unplaced ``"run"``-kind ``Requirement``.

    The decorated function takes a [RunView][] and returns ``None`` (the run
    passes), or the [Outcome][] of [ok][], [refuse][] or [finding][]. It is
    called once per run; returning anything else raises ``TypeError`` at
    evaluation. The result has no scope until it is put in a report's,
    section's or chart's ``requires`` list, which supplies one, and its
    ``unknown`` is ``None`` because the function decides its own
    indeterminate cases. Wrap it in [any_run][] to pass when one run passes
    rather than all.

    Args:
        statement: What the requirement asks of a run, as listed in the
            report's "what this report needs" panel. Also the reason given
            when the function returns ``None``.

    Returns:
        A decorator that replaces the function with the ``Requirement``.

    Example:
        ```python
        from fabricgym.reporting import refuse, requirement


        @requirement("the run's manifest carries a metrics block")
        def has_metrics(run):
            if not run.manifest.get("metrics"):
                return refuse("manifest carries no metrics block")
        ```

    Since: v1.0.0
    """

    def wrap(fn: Check) -> Requirement:
        def check(loader: RunDataLoader) -> Outcome:
            result = fn(RunView(loader))
            if result is None:
                return Outcome("satisfied", statement)
            if not isinstance(result, Outcome):
                raise TypeError(
                    f"requirement {statement!r}: its check returned "
                    f"{type(result).__name__}; return nothing, ok(...), refuse(...) "
                    "or finding(...)"
                )
            return result

        return Requirement(statement=statement, unknown=None, check=check, kind="run")

    return wrap


def any_run(requirement: Requirement) -> Requirement:
    """``requirement``, satisfied when at least one run satisfies it.

    Changes only the quantifier, which applies when per-run outcomes are
    folded into one (a requirement at report or section scope, or at chart
    scope in a section that is not ``per_fabric``). A finding still beats
    an unmet outcome when no run is satisfied.

    Args:
        requirement: The requirement to relax; it is copied, not changed.

    Since: v1.0.0
    """
    return dataclasses.replace(requirement, quantifier="any")


def requires_tiers(min_tiers: int, message: str | None = None) -> Requirement:
    """The fabric has at least ``min_tiers`` tiers.

    [topology_tiers][] with the policy every shipped report uses: every run
    must pass, and a run with no topology artifact is not held against it.

    Args:
        min_tiers: The fewest switch tiers the fabric may have.
        message: What renders in the element's place when unmet; ``None``
            keeps the generic "fabric is single-tier" (or "has K tiers") text.

    Since: v1.0.0
    """
    return topology_tiers(min_tiers, quantifier="all", unknown="satisfied", message=message)
