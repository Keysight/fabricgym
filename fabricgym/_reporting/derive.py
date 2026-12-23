"""Derive a chart spec's data requirements from what it actually reads.

A report's contract is not hand-maintained: it is computed from the fields
the renderer (``render/chart_renderer.py``) consumes as column names on
each ``ChartSpec`` variant. This keeps requirements from drifting out of
sync with the specs — over-requiring (padding a contract with columns no
chart uses) and under-requiring (missing a column a chart silently needs)
are both derivation bugs, not authoring choices.

``derive_requirements(entry: Chart) -> list[Requirement]`` — composing
these into per-binding requirements — deliberately does not live here. It is
``report.derive_requirements``, next to the ``Chart`` it takes:
importing ``Chart`` into this module would invert the dependency, since
``report.py`` already imports ``referenced_columns_by_binding`` from here.
This module stays one level down, answering only what a *spec* reads —
``referenced_columns``, ``referenced_columns_by_binding`` and
``referenced_bindings`` — and ``report.py`` composes those into requirements.
"""

from __future__ import annotations

import string

from fabricgym._domain.visualization import (
    BarSpec,
    CdfSpec,
    ChartSpec,
    ExpandableTableSpec,
    GroupedBarSpec,
    HeatmapSpec,
    LineSpec,
    ScatterSpec,
    TableSpec,
)

_formatter = string.Formatter()


def _base_field_name(field_name: str) -> str:
    """Truncate a ``Formatter.parse`` field name to the part ``format_map``
    actually looks up in the mapping.

    ``Formatter.parse`` returns the field name including any indexing or
    attribute-access suffix (``"col[0]"``, ``"col.attr"``), but the renderer
    resolves each field via ``template.format_map(row)``, which splits on
    the first ``.`` or ``[`` and looks up only the base name in the row
    mapping. Deriving the suffixed form as a column would both invent a
    column no frame has and miss the real one that is actually read.
    """
    for i, ch in enumerate(field_name):
        if ch in ".[":
            return field_name[:i]
    return field_name


def _template_columns(template: str) -> set[str]:
    """Column names named in a ``str.format`` template's ``{...}`` fields."""
    return {
        _base_field_name(field_name)
        for _, field_name, _, _ in _formatter.parse(template)
        if field_name
    }


def _where_columns(spec: ChartSpec) -> set[str]:
    """The ``where`` row-filter is common to every spec via ``_SpecBase``;
    its keys are column names checked for equality against a literal.

    Deliberately excluded for ``ExpandableTableSpec``: ``chart_renderer
    .render_chart`` raises immediately for this spec kind (it is
    report-internal, rendered by the report layer instead), and that
    rendering builds its filter only from ``spec.detail.where`` merged with
    ``detail_filter_column`` — it never reads the outer ``spec.where`` at
    all. Deriving it would require
    columns nothing ever reads, which is exactly the over-requiring this
    module exists to prevent.
    """
    if isinstance(spec, ExpandableTableSpec):
        return set()
    return set(spec.where) if spec.where else set()


def _own_columns(spec: ChartSpec) -> set[str]:
    """Columns ``spec``'s own fields reference, not counting a nested
    ``detail`` spec (``ExpandableTableSpec`` only) — see
    ``referenced_columns_by_binding`` for how the two are combined
    per-binding.

    Deliberately excludes anything that is a label, format spec,
    scale/enum choice, or other rendering metadata rather than a column
    name — that exclusion is what keeps a derived contract from
    over-requiring.
    """
    columns = _where_columns(spec)
    match spec:
        case CdfSpec():
            columns |= set(spec.columns)
            if spec.color_by:
                columns.add(spec.color_by)
        case HeatmapSpec():
            columns |= {spec.row, spec.col, spec.value}
            if spec.value_range_columns:
                columns |= set(spec.value_range_columns)
        case ScatterSpec():
            columns |= {spec.x, spec.y}
            if spec.size:
                columns.add(spec.size)
            if spec.label_template is not None:
                columns |= _template_columns(spec.label_template)
        case GroupedBarSpec():
            columns |= {spec.x, *spec.ys}
        case LineSpec():
            columns |= {spec.x, spec.y}
            if spec.color_by:
                columns.add(spec.color_by)
            if spec.ci_lower:
                columns.add(spec.ci_lower)
            if spec.ci_upper:
                columns.add(spec.ci_upper)
            if spec.shade_column:
                columns.add(spec.shade_column)
        case BarSpec():
            columns |= {spec.x, spec.y}
            if spec.color_by:
                columns.add(spec.color_by)
        case TableSpec():
            columns |= {c.col for c in spec.columns}
            if spec.threshold_styling is not None:
                columns.add(spec.threshold_styling.column)
            for highlight in spec.highlights:
                columns.add(highlight.flag)
                if highlight.reason:
                    columns.add(highlight.reason)
        case ExpandableTableSpec():
            columns |= {c.col for c in spec.columns}
            columns.add(spec.row_key_column)
        case _:
            # Mirrors chart_renderer.render_chart's own case _: raise — an
            # unmatched spec (a union member added without teaching this
            # function about it, or any other invariant violation) must
            # fail loudly rather than silently return only the where-derived
            # columns, which would be exactly the under-derivation this
            # module exists to prevent.
            raise ValueError(f"referenced_columns: unhandled chart kind {spec.kind!r}")
    return columns


def plotted_value_columns(spec: ChartSpec) -> tuple[str, ...]:
    """The columns whose values ``spec`` draws: the y of a line, scatter or
    bar, a grouped bar's ys, a CDF's columns, a heatmap's value.

    Empty for tables, which show whatever cells they have: one empty column
    does not make a table meaningless the way an all-null y makes a plot.
    """
    if isinstance(spec, (LineSpec, ScatterSpec, BarSpec)):
        return (spec.y,)
    if isinstance(spec, GroupedBarSpec):
        return tuple(spec.ys)
    if isinstance(spec, CdfSpec):
        return tuple(spec.columns)
    if isinstance(spec, HeatmapSpec):
        return (spec.value,)
    return ()


def referenced_columns_by_binding(spec: ChartSpec) -> dict[str, set[str]]:
    """Which columns are required of which binding.

    A later task builds per-binding requirements from this. Collapsing
    everything into one flat set (as ``referenced_columns`` does) would make
    a consumer over-require: for ``ExpandableTableSpec``, whose two bindings
    can be two different source tables, it would demand every column of
    both tables against both bindings rather than only the columns each
    binding itself must supply.

    For every spec but ``ExpandableTableSpec`` there is exactly one binding,
    so this is one entry equal to ``referenced_columns(spec)``.
    ``ExpandableTableSpec`` binds two: its own summary source (its
    ``columns[].col`` and ``row_key_column``; its outer ``where`` is
    excluded — see ``_where_columns``) and its nested ``detail`` spec's own
    source (``detail``'s own referenced columns, plus
    ``detail_filter_column`` — a filter key applied against the *detail*
    table, not the summary table, as the report layer's expandable-table
    rendering applies it).

    If both of an ``ExpandableTableSpec``'s bindings happen to name the same
    source, this collapses to one entry holding the union of both sides —
    that is correct (the one underlying table must supply every column
    either side needs), not a collision to guard against.
    """
    if isinstance(spec, ExpandableTableSpec):
        result: dict[str, set[str]] = {}
        result.setdefault(spec.binding, set()).update(_own_columns(spec))
        detail_columns = referenced_columns(spec.detail) | {spec.detail_filter_column}
        result.setdefault(spec.detail.binding, set()).update(detail_columns)
        return result
    return {spec.binding: _own_columns(spec)}


def referenced_columns(spec: ChartSpec) -> set[str]:
    """Every column name the renderer reads out of ``spec``'s source
    table(s), across all of its bindings.

    Expressed in terms of ``referenced_columns_by_binding`` so the flat
    union and the per-binding view can never disagree.
    """
    columns: set[str] = set()
    for binding_columns in referenced_columns_by_binding(spec).values():
        columns |= binding_columns
    return columns


def referenced_bindings(spec: ChartSpec) -> list[str]:
    """The source binding(s) ``spec`` resolves against.

    Every spec binds to exactly one source (``spec.binding``) except
    ``ExpandableTableSpec``, which additionally binds its nested ``detail``
    spec's own source.
    """
    if isinstance(spec, ExpandableTableSpec):
        return [spec.binding, spec.detail.binding]
    return [spec.binding]
