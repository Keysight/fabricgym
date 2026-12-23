"""A report's structure as text: what ``fabricgym results explain`` prints.

Reads only the ``Report`` value and ``derive.referenced_columns_by_binding``,
so it works before any plugin is installed. Derived requirements are not
listed; each chart's ``reads`` line is what they are derived from.
"""

from __future__ import annotations

from fabricgym._reporting.criteria import Criterion
from fabricgym._reporting.derive import referenced_columns_by_binding
from fabricgym._reporting.report import Chart, Report, WorkloadSlot
from fabricgym._reporting.requirements import Requirement


def _requirement_line(indent: str, requirement: Requirement) -> str:
    quantifier = ", any run" if requirement.quantifier == "any" else ""
    return f"{indent}requires ({requirement.scope}{quantifier}): {requirement.statement}"


def _criterion_line(criterion: Criterion) -> str:
    value = criterion.value
    return (
        f"  criterion {criterion.id}: "
        f"{value.agg}({value.binding}.{value.column}) {criterion.bound.statement()}"
    )


def _chart_lines(chart: Chart) -> list[str]:
    lines = [f"    chart {chart.id}: {chart.heading}"]
    for binding, columns in referenced_columns_by_binding(chart.chart).items():
        lines.append(f"      reads {binding}: {', '.join(sorted(columns))}")
    lines.extend(_requirement_line("      ", r) for r in chart.requires)
    return lines


def explain(report: Report) -> str:
    """``report``'s requirements, criteria, sections and charts, one per line."""
    lines = [f"{report.id} — {report.title}"]
    lines.extend(_requirement_line("  ", r) for r in report.requires)
    lines.extend(_criterion_line(c) for c in report.criteria)
    for entry in report.sections:
        if isinstance(entry, WorkloadSlot):
            lines.append(f"  slot {entry.key}: {entry.title} [workload diagnostics]")
            continue
        layout = "per fabric" if entry.per_fabric else "combined"
        lines.append(f"  section {entry.key}: {entry.title} [{layout}]")
        lines.extend(_requirement_line("    ", r) for r in entry.requires)
        for chart in entry.charts:
            lines.extend(_chart_lines(chart))
    return "\n".join(lines) + "\n"
