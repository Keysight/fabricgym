"""Report value types: the standalone thing a report is.

A report is not a hardcoded module constant, which is what the report
these types replaced was — it is a value you can hold, hand a set of runs
to, and ask what it needs, before any workload plugin is installed and
before a single run is in hand. That
is why ``Report.requirements()`` never touches a registry: everything it
returns is either author-declared on the report/section/chart, or derived
straight from each chart's own spec via ``derive.derive_requirements``.

``ReportRegistry`` mirrors ``sources.SourceRegistry``: the same method
names (``register``/``get``/``names``) and the same "unknown lookup names
the registered set" error style, so both registries read the same way to a
caller.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from fabricgym._domain.visualization import (
    ChartSpec,
    ExpandableTableSpec,
    HighlightSpec,
    TableColumnSpec,
)
from fabricgym._reporting.criteria import Criterion
from fabricgym._reporting.derive import plotted_value_columns, referenced_columns_by_binding
from fabricgym._reporting.handles import empty_text_for
from fabricgym._reporting.requirements import (
    Requirement,
    Scope,
    columns_present,
    schema_conforms,
    source_available,
    values_present,
)

DEFAULT_PLACEHOLDER = "Data not available."
"""What a chart slot says when nothing more specific was declared."""


class PlacementConflictError(ValueError):
    """Raised when a requirement's explicit scope disagrees with where it is placed.

    Since: v1.0.0
    """


# Which explicit scopes each placement accepts. A section or chart also
# accepts "per_run": `resolve._evaluate` splits per run whenever a
# requirement's own scope says "per_run", independent of which element it
# is attached to (see its docstring and `generate._section_notes`, which
# reads a per-run-evaluated *section*-scoped requirement to degrade one
# fabric's slot without collapsing its neighbours' -- a section-scoped
# requirement placed with scope="section" is instead combined once, by
# quantifier, over the whole run set). Rejecting "per_run" here would make
# that reachable engine behavior unreachable through authoring.
_ACCEPTED: dict[str, frozenset[str]] = {
    "report": frozenset({"report"}),
    "section": frozenset({"section", "per_run"}),
    "chart": frozenset({"chart", "per_run"}),
}


def _place(requirements: list[Requirement], scope: Scope, where: str) -> list[Requirement]:
    """``requirements`` with ``scope`` filled in wherever it was left unset."""
    placed = []
    for requirement in requirements:
        if requirement.scope is None:
            placed.append(dataclasses.replace(requirement, scope=scope))
        elif requirement.scope in _ACCEPTED[scope]:
            placed.append(requirement)
        else:
            raise PlacementConflictError(
                f"{where}: requirement {requirement.statement!r} declares scope "
                f"{requirement.scope!r} but is placed at {scope!r}"
            )
    return placed


def column(col: str, label: str | None = None, format: str | None = None) -> TableColumnSpec:
    """A table column: ``column(PFC_TOTALS.pause_frames, "Pause frames", ",.0f")``.

    Shorthand for [TableColumnSpec][] in a [TableSpec][] or
    [ExpandableTableSpec][] ``columns`` list. Pass a [ColumnRef][] from a
    source handle so a misspelt column fails at import.

    Args:
        col: The column to show, by name.
        label: The column header; ``None`` uses ``col``.
        format: A Python format spec, such as ``".2f"``, applied to numeric
            cells; ``None`` shows values as they are.

    Since: v1.0.0
    """
    return TableColumnSpec(col=col, label=label if label is not None else col, format=format)


def highlight(column: str, flag: str, reason: str | None = None) -> HighlightSpec:
    """A table highlight: ``column``'s cell is noteworthy where ``flag`` is true.

    Shorthand for [HighlightSpec][]. The source computes the flag; the
    report only marks the cell, and a long table lists flagged rows first.

    Args:
        column: The column whose cell is marked.
        flag: A boolean column of the same frame; a row where it is true has
            its ``column`` cell highlighted.
        reason: A text column saying why, shown as the cell's tooltip and in
            a notes column; ``None`` for no explanation.

    Since: v1.0.0
    """
    return HighlightSpec(column=column, flag=flag, reason=reason)


@dataclass(frozen=True)
class Chart:
    """One chart in a section: a stable id, the spec, What/Why prose, an
    optional placeholder override, and any author-declared requirements
    beyond the ones ``derive_requirements`` derives from the spec itself.

    The heading is the spec's ``title``. The placeholder shown when a
    binding has no data is this chart's ``placeholder`` if set, else the
    ``empty`` text the binding's handle declared, else
    ``DEFAULT_PLACEHOLDER``.

    Since: v1.0.0
    """

    id: str
    """Unique across the report's charts and section keys: it becomes the HTML
    element id, the nav anchor and the ``figure_digest`` key, and must be
    usable as an HTML id. Generation raises on a duplicate or unusable one."""
    chart: ChartSpec
    """What to draw. Its ``title`` is the heading, and the source or role it
    binds decides which requirements are derived for this chart."""
    what: str = ""
    """What the chart shows, rendered as a "What:" line under the heading;
    ``""`` omits it."""
    why: str = ""
    """Why it matters, rendered as a "Why:" line; ``""`` omits it."""
    placeholder: str | None = None
    """Text shown in the chart's place when its binding has no data,
    overriding the handle's ``empty`` text; ``None`` falls back to that, then
    to "Data not available."."""
    requires: list[Requirement] = field(default_factory=list)
    """Requirements beyond the derived ones. Unscoped entries get ``"chart"``
    scope; ``"per_run"`` is also accepted. An unmet one replaces the chart
    with its message."""

    def __post_init__(self) -> None:
        object.__setattr__(self, "requires", _place(self.requires, "chart", f"chart {self.id!r}"))

    @property
    def heading(self) -> str:
        return self.chart.title

    def placeholder_for(self, binding: str) -> str:
        """The text shown in place of this chart when ``binding`` has no data.

        ``placeholder`` if set, else the ``empty`` text a handle declared for
        ``binding``, else "Data not available.". An expandable table asks
        once per binding, so its detail table can say something different.
        """
        return self.placeholder or empty_text_for(binding) or DEFAULT_PLACEHOLDER


@dataclass(frozen=True)
class Section:
    """A group of charts rendered together, under one heading.

    ``per_fabric`` (the default) renders each chart once per fabric;
    ``False`` renders it once over every fabric's concatenated table.
    ``requires`` holds section-scoped requirements beyond what its charts
    derive on their own. A section whose own requirements are unmet renders
    one note line in place of its charts.

    Since: v1.0.0
    """

    key: str
    """The section's anchor and status key; unique across the report's section
    keys and chart ids, and usable as an HTML id."""
    title: str
    """The section heading."""
    per_fabric: bool = True
    """``True`` draws each chart once per run, so one fabric's missing data
    degrades only its own item; ``False`` draws each chart once over every
    run's rows concatenated."""
    collapsible: bool = False
    """``True`` renders the section as a closed "diagnostic drilldown" the
    reader expands; ``False`` renders it open."""
    requires: list[Requirement] = field(default_factory=list)
    """Section requirements. Unscoped entries get ``"section"`` scope, judged
    once over the run set by quantifier; a ``"per_run"`` entry is judged per
    run instead, so in a ``per_fabric`` section only the failing fabrics get a
    note, and the section collapses to one note only when every run fails."""
    charts: list[Chart] = field(default_factory=list)
    """The charts, in display order."""

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "requires", _place(self.requires, "section", f"section {self.key!r}")
        )


@dataclass(frozen=True)
class WorkloadSlot:
    """A placeholder for a workload plugin's own diagnostics charts.

    Its charts are not known at definition time: they are resolved at
    generate time from whichever workload the runs being reported on
    actually used. It therefore contributes no derived requirements —
    there is nothing on a ``WorkloadSlot`` yet to derive them from.

    Since: v1.0.0
    """

    key: str
    """The slot's anchor; unique across the report's section keys and chart
    ids, like [Section][]'s."""
    title: str
    """The heading the workload's charts appear under."""
    placeholder: str = "No workload diagnostics available."
    """What the slot says when the runs' workload publishes no diagnostics."""


Suggest = Callable[[str, Mapping[str, Mapping[str, Any]]], list[str]]
"""``suggest(run_id, manifests) -> run ids``: see ``Report.suggest``."""


@dataclass(frozen=True)
class Report:
    """A report, held as a value: an id, a title, optional prose, its own
    report-scoped requirements and acceptance criteria, and an ordered
    list of sections and workload slots.

    ``requirements()`` is the point of this type: it can be called with
    no registries populated and no runs in hand, because everything it
    returns is either declared directly on the report/section/chart or
    derived straight from a chart's own spec — never resolved against a
    role or source registry (see ``derive_requirements``).

    Since: v1.0.0
    """

    id: str
    """The report's name: how it is registered and selected, the default stem
    of its output files, and the id in its sidecar."""
    title: str
    """The page title."""
    sections: list[Section | WorkloadSlot]
    """The body, in display order."""
    prose: str = ""
    """The Summary paragraph, as plain text (escaped, not Markdown); ``""``
    renders "No summary."."""
    requires: list[Requirement] = field(default_factory=list)
    """Report requirements, given ``"report"`` scope. An unmet one refuses the
    report: [generate][] raises [ReportRefused][] and writes nothing."""
    criteria: list[Criterion] = field(default_factory=list)
    """The acceptance criteria that decide the report's verdict; ``[]`` gives
    the verdict ``"no_criteria"``."""
    suggest: Suggest | None = None
    """When the report does not apply to a run: the other runs that would make it
    apply, as run ids. Called with the run's id and every finished run's
    manifest by id (the run's own included); a viewer can link a compare of
    the run with them. Optional, and only ever a hint: it decides nothing."""

    def __post_init__(self) -> None:
        object.__setattr__(self, "requires", _place(self.requires, "report", f"report {self.id!r}"))

    def requirements(self) -> list[Requirement]:
        """Every requirement this report declares, at any scope: its own,
        each section's, each chart's, plus every chart's derived ones.

        A ``WorkloadSlot`` contributes nothing (see its docstring); only
        ``Section`` entries are walked for charts.
        """
        result = list(self.requires)
        for entry in self.sections:
            if isinstance(entry, WorkloadSlot):
                continue
            result.extend(entry.requires)
            for chart in entry.charts:
                result.extend(chart.requires)
                result.extend(derive_requirements(chart))
        return result


def derive_requirements(entry: Chart) -> list[Requirement]:
    """The requirements implied by ``entry.chart`` alone, derived rather
    than hand-maintained (see ``derive.py``'s module docstring).

    Uses ``referenced_columns_by_binding``, not the flat
    ``referenced_columns`` union: an ``ExpandableTableSpec`` binds two
    tables (its own summary source and its nested ``detail`` spec's
    source), and each binding's columns must be required only of that
    binding — folding both into one flat set would require every column
    of both tables against both bindings, over-requiring exactly the way
    this mechanism exists to prevent.

    Per binding, this emits:

    - ``source_available``, scoped ``"chart"``, ``unknown="unmet"``, with
      ``entry.placeholder_for(binding)`` as its message, so the
      requirement's rendered message matches what the chart renders in
      that binding's place.
    - ``columns_present`` for that binding's own referenced columns,
      same scope and ``unknown`` policy.
    - ``values_present`` for the columns a plot draws (its main binding
      only; tables draw none), so an all-null y is a stated gap rather than
      empty axes.
    - ``schema_conforms``, only when the binding is a *role* rather than
      a bare source — a source has no schema to conform to here; a role
      does, and that is the one place a role's contract is checked.

    Whether a binding is a role or a source is read off ``entry.chart``
    (or, for the detail binding, ``entry.chart.detail``) by checking
    which of ``source_key``/``source``/``role`` is actually set, not by
    guessing from the binding string itself — a source and a role are
    allowed to share a stem, so the string alone can't tell them apart.
    """
    spec = entry.chart
    by_binding = referenced_columns_by_binding(spec)
    role_bindings = {spec.role} if spec.role is not None else set()
    if isinstance(spec, ExpandableTableSpec) and spec.detail.role is not None:
        role_bindings.add(spec.detail.role)

    result: list[Requirement] = []
    for binding, columns in by_binding.items():
        result.append(
            source_available(
                binding, scope="chart", unknown="unmet", message=entry.placeholder_for(binding)
            )
        )
        result.append(columns_present(binding, sorted(columns), scope="chart", unknown="unmet"))
        if binding == spec.binding and (plotted := plotted_value_columns(spec)):
            result.append(values_present(binding, plotted, scope="chart", unknown="unmet"))
        if binding in role_bindings:
            result.append(schema_conforms(binding, scope="chart", unknown="unmet"))
    return result


class UnknownReportError(ValueError):
    """Raised when a name is requested that no registered report has.

    Since: v1.0.0
    """


class DuplicateReportError(ValueError):
    """Raised when a report id is registered more than once."""


class ReportRegistry:
    """A named collection of ``Report``, keyed by ``id``.

    An unknown id names the registered ones in its error. Pass one to a
    function that takes a registry to run against a set of reports other than
    the installed ones.

    Since: v1.0.0
    """

    def __init__(self) -> None:
        self._reports: dict[str, Report] = {}

    def register(self, report: Report) -> None:
        """Add ``report``; raises ``ValueError`` if its id is taken."""
        if report.id in self._reports:
            raise DuplicateReportError(f"report {report.id!r} is already registered")
        self._reports[report.id] = report

    def get(self, id: str) -> Report:
        """The report registered as ``id``; raises ``UnknownReportError`` naming the registered ids."""
        try:
            return self._reports[id]
        except KeyError:
            raise UnknownReportError(
                f"unknown report {id!r}; registered: {sorted(self._reports)}"
            ) from None

    def names(self) -> list[str]:
        """The registered report ids, sorted."""
        return sorted(self._reports)

    def all(self) -> list[Report]:
        """Every registered report, in registration order.

        Since: v1.0.0
        """
        return list(self._reports.values())


default_report_registry = ReportRegistry()
