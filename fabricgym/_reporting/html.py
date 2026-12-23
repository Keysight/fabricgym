"""HTML emission: the six parts a generated report renders, in order.

This module is deliberately dumb. It takes figures and statuses that are
already decided and turns them into a page; it resolves nothing, builds no
frame and makes no judgment. ``generate.py`` decides, this renders, and
keeping the two apart is what lets the section order and the anchors be
asserted on without a run on disk.

The six parts, in the order they appear, are provenance, the author's
prose, the acceptance summary, the sections themselves, the requirements
and coverage section, and — alongside the page rather than in it — the
sidecar. The anchors (``provenance``, ``prose``, ``acceptance``,
``section-<key>``, ``coverage``) are part of the contract: they are what
the nav links point at and what a reader is sent to from elsewhere.

Two things were reused verbatim from the report this one replaced
rather than rewritten, because a port that changes the look while
claiming parity is not a port: the stylesheet, and the ``<div
class="plot">`` / ``<p class="placeholder">`` markup that
``_common.fig_to_html`` emits. A degraded element renders its message in
exactly the markup that report rendered a placeholder in. Four rules did
not survive the compliance machinery they served: ``.details-link`` and
its hover went with the banner that linked to the validation detail, and
``.error`` and ``.warning`` went with the validator itself. Those last
two were kept one change longer, on the chance that migrating the
validator's acceptance rules would want a severity beyond
pass/fail/unevaluable — it did not, and the migrated criteria render
through ``.pass``/``.fail``/``.info`` like every other verdict, so they
are pruned rather than carried as permanently dead colour.

**Findings render as results, never as gaps.** A finding takes its
element's slot and states its outcome there, and it is additionally
collected under the acceptance summary. It never appears in the coverage
section's gap list — the motivating finding is a fabric whose buffers
never filled, which is the best possible outcome and must not be
presented as missing data.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import plotly.graph_objects as go
from plotly.offline import get_plotlyjs_version

from fabricgym._reporting._common import (
    LEGEND_SINGLE_SELECT_JS,
    escape_html,
    fig_to_html,
)
from fabricgym._reporting.render.table_cells import Cell, TableCells
from fabricgym._reporting.sidecar import RunProvenance

if TYPE_CHECKING:  # pragma: no cover - typing only
    from fabricgym._reporting.criteria import CriterionResult
    from fabricgym._reporting.requirements import Requirement
    from fabricgym._reporting.resolve import ElementStatus

# The plotly.js the installed plotly.py writes figure JSON for: a hard-coded
# version drifts behind every plotly bump.
PLOTLY_CDN = f'<script src="https://cdn.plot.ly/plotly-{get_plotlyjs_version()}.min.js"></script>'

_STATUS_ICONS = {
    "pass": ("pass", "&#10003;"),
    "fail": ("fail", "&#10007;"),
    "unevaluable": ("info", "&#8505;"),
}

_VERDICT_TEXT = {
    "pass": "ACCEPTED",
    "fail": "NOT ACCEPTED",
    "unevaluable": "NOT EVALUABLE",
    "no_criteria": "No acceptance criteria",
}

_CSS = """    body {
        font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
        max-width: 1400px;
        margin: 0 auto;
        padding: 20px;
        background: #f8f9fa;
        color: #333;
    }
    h1 { color: #1a1a2e; border-bottom: 3px solid #16213e; padding-bottom: 10px; }
    h2 { color: #16213e; margin-top: 30px; }
    h3 { color: #0f3460; }
    .nav {
        background: white; padding: 12px 20px; border-radius: 8px;
        margin: 15px 0; box-shadow: 0 1px 3px rgba(0,0,0,0.12);
    }
    .nav a { color: #16213e; text-decoration: none; font-weight: 600; }
    .nav a:hover { text-decoration: underline; }
    .plot {
        margin: 15px 0; background: white; padding: 10px;
        border-radius: 8px; box-shadow: 0 1px 3px rgba(0,0,0,0.12);
    }
    .plot h4 { margin: 5px 10px; color: #333; }
    .plot img { max-width: 100%; height: auto; }
    .overall-status {
        font-size: 1.3em; padding: 15px; border-radius: 8px;
        margin: 20px 0; text-align: center;
    }
    .overall-status.pass { background: #e8f5e9; color: #2e7d32; border: 2px solid #2e7d32; }
    .overall-status.fail { background: #ffebee; color: #c62828; border: 2px solid #c62828; }
    .validation-table { width: 100%; border-collapse: collapse; margin: 20px 0; }
    .validation-table th, .validation-table td {
        padding: 10px 14px; text-align: left; border-bottom: 1px solid #e0e0e0;
    }
    .validation-table th { background: #16213e; color: white; }
    .validation-table td:first-child { width: 50px; text-align: center; font-size: 1.1em; }
    .provenance-runs td:first-child { width: auto; text-align: left; font-size: inherit; }
    .pass { color: #2e7d32; font-weight: bold; }
    .fail { color: #c62828; font-weight: bold; }
    .info { color: #1565c0; }
    ul { margin: 0; padding-left: 20px; }
    .metadata { color: #666; font-size: 0.9em; }
    .placeholder {
        background: #fff3e0; padding: 20px; border-radius: 8px;
        border-left: 4px solid #ff9800; color: #e65100; margin: 15px 0;
    }
    .subsection {
        margin: 25px 0; padding: 0;
    }
    .subsection h3 {
        border-bottom: 1px solid #ddd; padding-bottom: 8px;
    }
    .talking-point {
        background: #f0f4f8; padding: 10px 16px; border-radius: 8px;
        border-left: 4px solid #16213e; margin: 5px 10px 10px 10px;
        font-size: 0.95em;
    }
    .talking-point p { margin: 4px 0; }
    .talking-point b { color: #16213e; }
    details.diagnostic {
        margin: 30px 0 0 0; background: white; border-radius: 8px;
        border: 1px solid #e0e0e0; box-shadow: 0 1px 3px rgba(0,0,0,0.12);
    }
    details.diagnostic > summary {
        cursor: pointer; padding: 6px 20px; list-style-position: outside;
        border-radius: 8px; user-select: none;
    }
    details.diagnostic[open] > summary {
        border-bottom: 1px solid #e0e0e0; border-radius: 8px 8px 0 0;
    }
    details.diagnostic > summary:hover { background: #f0f4f8; }
    details.diagnostic > summary > h2 { display: inline; margin: 0; }
    details.diagnostic > summary > .drilldown-hint {
        display: block; color: #666; font-size: 0.8em; font-weight: 400;
        margin-top: 4px; text-transform: uppercase; letter-spacing: 0.04em;
    }
    details.diagnostic[open] > summary > .drilldown-hint { visibility: hidden; }
    details.diagnostic > *:not(summary) { margin-left: 20px; margin-right: 20px; }
    details.diagnostic > *:last-child { margin-bottom: 20px; }
    .expandable-table { margin: 5px 10px 15px 10px; }
    .er-row {
        display: grid; grid-template-columns: repeat(var(--er-cols), 1fr);
        gap: 8px; padding: 8px 12px 8px 30px; align-items: center;
        position: relative;
    }
    .er-header {
        background: #1a2332; color: white; font-weight: 600;
        border-radius: 6px 6px 0 0;
    }
    .er-cell { text-align: center; }
    details.expandable-row { border: 1px solid #e0e0e0; border-top: none; }
    details.expandable-row:nth-of-type(even) > summary { background: #f0f4f8; }
    details.expandable-row > summary { cursor: pointer; user-select: none; }
    details.expandable-row > summary::before {
        content: "\\25B6"; position: absolute; left: 12px; top: 50%;
        transform: translateY(-50%); font-size: 0.7em; color: #16213e;
        transition: transform 0.15s ease;
    }
    details.expandable-row[open] > summary::before {
        transform: translateY(-50%) rotate(90deg);
    }
    details.expandable-row > summary:hover { background: #e3ecf5; }
    details.expandable-row > summary:hover::before { color: #c0392b; }
    details.expandable-row[open] > summary { border-bottom: 1px solid #e0e0e0; }
    .data-table { width: 100%; border-collapse: collapse; margin: 8px 0; font-size: 0.92em; }
    .data-table th {
        background: #1a2332; color: white; font-weight: 600;
        padding: 7px 10px; text-align: center;
    }
    .data-table td { padding: 5px 10px; text-align: center; border-bottom: 1px solid #e0e0e0; }
    .data-table tr:nth-child(odd) td { background: #f0f4f8; }
    /* An outline, not an inset shadow: in a collapsed-border table the shared
       row borders paint over a shadow's top edge, so the ring never closed. Inset
       3px so two highlighted neighbours read as two boxes, not one thick bar. */
    .data-table td.noteworthy { outline: 2px solid #6a4fb3; outline-offset: -3px; font-weight: 700; }
    .data-table td.noteworthy:not([style]) { background: #ece6f8; }
    .data-table td.noted { text-align: left; color: #4a3a80; font-size: 0.95em; }
    .table-summary { margin: 6px 10px; color: #555; font-size: 0.9em; }
    details.table-all > summary {
        cursor: pointer; margin: 6px 10px; color: #16213e; font-weight: 600; user-select: none;
    }
    .overall-status.info { background: #e3f2fd; color: #1565c0; border: 2px solid #1565c0; }
    ul.findings, ul.gaps { margin: 10px 0; padding-left: 24px; }
    ul.findings li, ul.gaps li { margin: 6px 0; }
    ul.findings li { color: #2e7d32; }
    ul.gaps li { color: #e65100; }
"""
"""The stylesheet, carried across from the report this one replaced.

Reused rather than rewritten so the generated page is visually the same
document, plus the handful of rules the parts this design adds need
(a third verdict state, the coverage lists, a finding's own styling).
"""


@dataclass(frozen=True)
class ChartBlock:
    """One chart's slot: either a figure, or the message shown in its place.

    ``run`` is set only inside a per-fabric section, where it names the
    fabric the item belongs to and becomes that item's heading — matching
    the ported report, which titles each per-fabric item with its fabric
    name.
    """

    id: str
    heading: str
    what: str = ""
    why: str = ""
    fig: go.Figure | None = None
    message: str = ""
    run: str | None = None


@dataclass(frozen=True)
class TableRow:
    """One disclosure row: its formatted summary cells and its detail figure.

    ``placeholder`` is what the expansion shows when the row has no detail
    figure -- a swept size nobody sampled still gets a row in the summary,
    and dropping it would misrepresent the sweep.
    """

    cells: list[str]
    fig: go.Figure | None = None
    placeholder: str = ""


@dataclass(frozen=True)
class TableBlock:
    """An expandable table: a summary table plus one figure per row.

    A separate block type from ``ChartBlock`` because it is not one figure.
    ``render_chart``'s contract is one spec to one ``Figure``, which is
    exactly why it refuses this kind and why rendering it lives in the
    report layer -- here -- rather than in the generic renderer.
    """

    id: str
    heading: str
    what: str = ""
    why: str = ""
    run: str | None = None
    column_labels: list[str] = field(default_factory=list)
    placeholder: str = ""
    rows: list[TableRow] = field(default_factory=list)


LONG_TABLE_ROWS = 15
"""Past this many rows a table leads with its highlighted rows and collapses
the whole of itself (docs/site/contributing/design/reporting.md#tables)."""


@dataclass(frozen=True)
class DataTableBlock:
    """A ``TableSpec`` as an HTML table: its cells, already formatted and
    flagged by ``table_cells``. ``placeholder`` is what shows under the
    header when the table has no rows."""

    id: str
    heading: str
    cells: TableCells
    what: str = ""
    why: str = ""
    run: str | None = None
    placeholder: str = ""


Block = ChartBlock | TableBlock | DataTableBlock
"""One slot in a section: a single figure, an expandable table, or a table."""


@dataclass(frozen=True)
class SectionBlock:
    """One section: its anchor key, its title, and its chart slots.

    ``message`` is a section-scoped statement that replaces the body
    entirely — the shape the ported report uses for a section that is
    wholly inapplicable to the runs in hand (a single-tier fabric has no
    uplinks to show), which is one note line rather than a section full of
    identical placeholders.
    """

    key: str
    title: str
    per_fabric: bool = False
    collapsible: bool = False
    message: str = ""
    charts: list[Block] = field(default_factory=list)


def render_document(
    *,
    title: str,
    prose: str,
    provenance: Sequence[RunProvenance],
    verdict: str,
    criteria: Sequence[CriterionResult],
    findings: Sequence[ElementStatus],
    sections: Sequence[SectionBlock],
    requirements: Sequence[Requirement],
    gaps: Sequence[ElementStatus],
    interactive: bool,
) -> str:
    """The whole page, as a string.

    ``gaps`` must be the unmet elements only; passing findings in here is
    the one mistake this signature exists to make awkward.
    """
    nav = _nav(sections)
    verdict_class, verdict_text = _verdict_parts(verdict)
    parts = [
        _provenance_html(provenance),
        _prose_html(prose),
        _acceptance_html(verdict_class, verdict_text, criteria, findings),
        _sections_html(sections, interactive),
        _coverage_html(requirements, gaps),
    ]
    scripts = f"{LEGEND_SINGLE_SELECT_JS}\n" if interactive else ""
    head_scripts = f"{PLOTLY_CDN}\n" if interactive else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{escape_html(title)}</title>
{_og_meta(title, provenance, verdict_text)}
{head_scripts}<style>
{_CSS}
</style>
</head>
<body>
<h1>{escape_html(title)}</h1>
<p class="metadata">Fabrics compared: {len(provenance)}</p>

<div class="nav">{nav}</div>
{"".join(parts)}
{scripts}</body>
</html>"""


# ---------------------------------------------------------------------------
# Part 1: provenance
# ---------------------------------------------------------------------------


def _provenance_html(provenance: Sequence[RunProvenance]) -> str:
    """Where every number in this report came from.

    One run gets a field/value table. Several get one table with a row per
    run, preceded by a single line stating every field all of them share:
    an experiment's runs differ in a column or two, and ten fields repeated for
    each of twenty runs buries those columns.

    Each field reads ``unknown`` when the manifest does not carry it (see
    ``sidecar.RunProvenance``) rather than being omitted, so a reader can
    tell "nothing recorded this" from "this report does not show it".
    """
    if not provenance:
        body = '<p class="placeholder">No runs to describe.</p>'
    elif len(provenance) == 1:
        body = _provenance_single(provenance[0])
    else:
        body = _provenance_combined(provenance)
    return f'\n<h2 id="provenance">Provenance</h2>\n{body}\n'


def _provenance_single(item: RunProvenance) -> str:
    rows = "".join(
        f"<tr><td>{escape_html(label)}</td><td>{escape_html(value)}</td></tr>"
        for label, value in item.rows()
    )
    return (
        f"<h3>{escape_html(item.label)}</h3>"
        f'<table class="validation-table">'
        f"<tr><th>Field</th><th>Value</th></tr>{rows}</table>"
    )


_PROVENANCE_ROW_KEYS = ("Run id", "Recorded at")
"""The fields that tell one row from another: always columns, never shared."""


def _provenance_combined(provenance: Sequence[RunProvenance]) -> str:
    table = [dict(item.rows()) for item in provenance]
    labels = [label for label, _ in provenance[0].rows()]
    shared: list[tuple[str, str]] = []
    columns: list[str] = list(_PROVENANCE_ROW_KEYS)
    for label in labels:
        if label in _PROVENANCE_ROW_KEYS:
            continue
        values = {row[label] for row in table}
        if label == "Run directory" and all(row[label] == row["Run id"] for row in table):
            continue  # the directory is named for the run: nothing to say
        if len(values) == 1:
            shared.append((label, values.pop()))
        else:
            columns.append(label)
    common = ""
    if shared:
        stated = " &middot; ".join(
            f"<b>{escape_html(label)}</b> {escape_html(value)}" for label, value in shared
        )
        common = (
            f'<p class="metadata provenance-common">'
            f"Common to all {len(provenance)} runs: {stated}</p>"
        )
    head = "".join(f"<th>{escape_html(label)}</th>" for label in columns)
    rows = "".join(
        "<tr>" + "".join(f"<td>{escape_html(row[label])}</td>" for label in columns) + "</tr>"
        for row in table
    )
    return f'{common}<table class="validation-table provenance-runs"><tr>{head}</tr>{rows}</table>'


# ---------------------------------------------------------------------------
# Part 2: the author's prose
# ---------------------------------------------------------------------------


def _prose_html(prose: str) -> str:
    """The report author's own words, if any.

    The heading is emitted even when the prose is empty: the six parts are
    a fixed, ordered contract, and a reader (or a test) looking for where
    the summary goes should find the same place either way.
    """
    body = f"<p>{escape_html(prose)}</p>" if prose else '<p class="metadata">No summary.</p>'
    return f'\n<h2 id="prose">Summary</h2>\n{body}\n'


# ---------------------------------------------------------------------------
# Part 3: the acceptance summary
# ---------------------------------------------------------------------------


def _acceptance_html(
    verdict_class: str,
    verdict_text: str,
    criteria: Sequence[CriterionResult],
    findings: Sequence[ElementStatus],
) -> str:
    """The verdict, every criterion's result, and every stated finding."""
    rows = ""
    for result in criteria:
        status_class, icon = _STATUS_ICONS[result.status]
        measured = "&mdash;" if result.value is None else f"{result.value:g}"
        detail = result.reason or ""
        rows += (
            "<tr>"
            f'<td class="{status_class}">{icon}</td>'
            f"<td>{escape_html(result.id)}</td>"
            f"<td>{escape_html(result.statement)}</td>"
            f"<td>{escape_html(result.run or 'all runs')}</td>"
            f"<td>{measured}</td>"
            f"<td>{escape_html(result.bound_statement)}</td>"
            f"<td>{escape_html(detail)}</td>"
            "</tr>"
        )
    table = (
        '<table class="validation-table">'
        "<tr><th>Result</th><th>Id</th><th>Criterion</th><th>Run</th>"
        "<th>Measured</th><th>Bound</th><th>Detail</th></tr>"
        f"{rows}</table>"
        if rows
        else '<p class="metadata">No acceptance criteria are declared by this report.</p>'
    )
    # A report without criteria states that in the table line and carries no
    # banner: it has no verdict to show.
    banner = (
        ""
        if not criteria
        else f'<div class="overall-status {verdict_class}">{verdict_text}</div>\n'
    )
    return (
        f'\n<h2 id="acceptance">Acceptance Summary</h2>\n'
        f"{banner}"
        f"{table}\n{_findings_html(findings)}"
    )


def _findings_html(findings: Sequence[ElementStatus]) -> str:
    """Stated findings, under results — never in the coverage gap list."""
    if not findings:
        return ""
    items = "".join(
        f"<li><b>{escape_html(status.key)}</b>"
        f"{_run_suffix(status.run)}: {escape_html(status.message)}</li>"
        for status in findings
    )
    return f'<h3>Findings</h3>\n<ul class="findings">{items}</ul>\n'


# ---------------------------------------------------------------------------
# Part 4: the sections
# ---------------------------------------------------------------------------


def _sections_html(sections: Sequence[SectionBlock], interactive: bool) -> str:
    html = ""
    for section in sections:
        anchor = section_anchor(section.key)
        heading = f'<h2 id="{escape_html(anchor)}">{escape_html(section.title)}</h2>'
        if section.message:
            # Wholly inapplicable to these runs: one note line, flat, never a
            # collapsible drilldown full of identical placeholders.
            html += f'\n{heading}\n<p class="placeholder">{escape_html(section.message)}</p>\n'
            continue
        body = (
            _per_fabric_body(section, interactive)
            if section.per_fabric
            else _combined_body(section, interactive)
        )
        if section.collapsible:
            html += (
                f'\n<details class="diagnostic">\n'
                f"<summary>{heading}"
                f'<span class="drilldown-hint">diagnostic drilldown &mdash; '
                f"click to expand</span>"
                f"</summary>\n{body}\n</details>\n"
            )
        else:
            html += f"\n{heading}\n{body}\n"
    return html


def section_anchor(key: str) -> str:
    """A section's anchor. Shared with the nav so the two cannot disagree."""
    return f"section-{key.replace('_', '-')}"


def _combined_body(section: SectionBlock, interactive: bool) -> str:
    if not section.charts:
        return f'<p class="placeholder">No charts in {escape_html(section.title)}.</p>'
    return "".join(_block_html(chart, chart.heading, interactive) for chart in section.charts)


def _per_fabric_body(section: SectionBlock, interactive: bool) -> str:
    """One subsection per chart, one item per fabric inside it.

    The What/Why talking point sits on the subsection, once, rather than
    being repeated against every fabric's copy of the same chart.
    """
    if not section.charts:
        return f'<p class="placeholder">No charts in {escape_html(section.title)}.</p>'
    html = ""
    for chart_id in _ordered_unique(chart.id for chart in section.charts):
        items = [chart for chart in section.charts if chart.id == chart_id]
        html += f'<div class="subsection"><h3>{escape_html(items[0].heading)}</h3>'
        html += _snippet_html(items[0])
        for item in items:
            html += _block_html(item, item.run or item.heading, interactive, snippet=False)
        html += "</div>"
    return html


def _block_html(block: Block, heading: str, interactive: bool, *, snippet: bool = True) -> str:
    """One slot, whichever kind it is."""
    if isinstance(block, TableBlock):
        return _table_html(block, heading, interactive, snippet=snippet)
    if isinstance(block, DataTableBlock):
        return _data_table_html(block, heading, snippet=snippet)
    return _chart_html(block, heading, interactive, snippet=snippet)


def _table_html(table: TableBlock, heading: str, interactive: bool, *, snippet: bool = True) -> str:
    """An expandable table: a header row, then one ``<details>`` per row.

    Native ``<details>`` disclosure, with each row's detail figure inside
    it -- the markup and the ``er-*`` class names are the ported report's,
    unchanged, so the stylesheet carried across styles it identically.
    """
    intro = _snippet_html(table) if snippet else ""
    parts = [
        f'<div class="plot"><h4>{escape_html(heading)}</h4>{intro}',
        f'<div class="expandable-table" style="--er-cols: {len(table.column_labels)};">',
        '<div class="er-row er-header">'
        + "".join(
            f'<span class="er-cell er-head">{escape_html(label)}</span>'
            for label in table.column_labels
        )
        + "</div>",
    ]
    if not table.rows:
        parts.append(
            f'<p class="placeholder">{escape_html(table.placeholder or "Data not available.")}</p>'
        )
    for index, row in enumerate(table.rows):
        cells = "".join(f'<span class="er-cell">{escape_html(cell)}</span>' for cell in row.cells)
        parts.append(f'<details class="expandable-row"><summary class="er-row">{cells}</summary>')
        if row.fig is not None:
            name = f"{table.id}-{index}"
            if table.run:
                # Two fabrics' copies of one table would otherwise share
                # every detail figure's element id.
                name = f"{name}@{table.run}"
            parts.append(fig_to_html(name, row.cells[0] if row.cells else "", row.fig, interactive))
        else:
            parts.append(
                f'<p class="placeholder">'
                f"{escape_html(row.placeholder or 'Data not available.')}</p>"
            )
        parts.append("</details>")
    parts.append("</div></div>")
    return "".join(parts)


def _data_table_html(block: DataTableBlock, heading: str, *, snippet: bool = True) -> str:
    """A table, highlighted cells marked; a long one leads with what is flagged.

    Past ``LONG_TABLE_ROWS`` rows the highlighted rows (or, with none, the
    first rows) show on their own above the whole table, collapsed: nothing
    is hidden, the flagged rows are just first. A highlighted cell keeps its
    threshold fill and gains a ring, so both read at once.
    """
    intro = _snippet_html(block) if snippet else ""
    cells = block.cells
    count = len(cells.rows)
    noted = any(cells.reasons(i) for i in range(count))
    parts = [f'<div class="plot"><h4>{escape_html(heading)}</h4>{intro}']
    if count <= LONG_TABLE_ROWS:
        parts.append(_data_table(cells, range(count), noted))
        if not count:
            parts.append(
                f'<p class="placeholder">'
                f"{escape_html(block.placeholder or 'Data not available.')}</p>"
            )
    else:
        flagged = cells.flagged_rows()
        lead = flagged or list(range(LONG_TABLE_ROWS))
        stated = f"{len(flagged)} highlighted" if flagged else "none highlighted"
        parts.append(f'<p class="table-summary">{count} rows &middot; {stated}</p>')
        parts.append(_data_table(cells, lead, noted))
        parts.append(
            f'<details class="table-all"><summary>Show all {count} rows</summary>'
            f"{_data_table(cells, range(count), noted)}</details>"
        )
    parts.append("</div>")
    return "".join(parts)


def _data_table(cells: TableCells, rows: Sequence[int], noted: bool) -> str:
    head = "".join(f"<th>{escape_html(label)}</th>" for label in cells.labels)
    if noted:
        head += "<th>Noted</th>"
    body = []
    for index in rows:
        tds = "".join(_data_cell(cell) for cell in cells.rows[index])
        if noted:
            tds += f'<td class="noted">{escape_html("; ".join(cells.reasons(index)))}</td>'
        body.append(f"<tr>{tds}</tr>")
    return f'<table class="data-table"><tr>{head}</tr>{"".join(body)}</table>'


def _data_cell(cell: Cell) -> str:
    attrs = ""
    if cell.flagged:
        attrs += ' class="noteworthy"'
        if cell.reason:
            attrs += f' title="{escape_html(cell.reason)}"'
    if cell.fill:
        attrs += f' style="background:{escape_html(cell.fill)}"'
    return f"<td{attrs}>{escape_html(cell.text)}</td>"


def _chart_html(chart: ChartBlock, heading: str, interactive: bool, *, snippet: bool = True) -> str:
    """One chart slot: the figure, or the message that stands in for it."""
    intro = _snippet_html(chart) if snippet else ""
    if chart.fig is not None:
        name = f"{chart.id}@{chart.run}" if chart.run else chart.id
        return fig_to_html(name, heading, chart.fig, interactive, intro_html=intro)
    message = chart.message or "Data not available."
    return (
        f'<div class="plot"><h4>{escape_html(heading)}</h4>{intro}'
        f'<p class="placeholder">{escape_html(message)}</p></div>'
    )


def _snippet_html(chart: Block) -> str:
    """The What/Why talking point, or "" when the author declared neither."""
    if not (chart.what or chart.why):
        return ""
    parts = []
    if chart.what:
        parts.append(f"<p><b>What:</b> {escape_html(chart.what)}</p>")
    if chart.why:
        parts.append(f"<p><b>Why:</b> {escape_html(chart.why)}</p>")
    return '<div class="talking-point">' + "".join(parts) + "</div>"


# ---------------------------------------------------------------------------
# Part 5: requirements and coverage
# ---------------------------------------------------------------------------


def _coverage_html(requirements: Sequence[Requirement], gaps: Sequence[ElementStatus]) -> str:
    """What the report needed, and what it did not get.

    Only unmet elements are listed as gaps. A finding is a result and was
    already stated under the acceptance summary; repeating it here would
    turn the best possible outcome into missing data.
    """
    rows = "".join(
        f"<tr><td>{escape_html(requirement.statement)}</td>"
        f"<td>{escape_html(requirement.scope or '')}</td>"
        f"<td>{escape_html(requirement.quantifier)}</td></tr>"
        for requirement in requirements
    )
    declared = (
        '<table class="validation-table">'
        "<tr><th>Requirement</th><th>Scope</th><th>Quantifier</th></tr>"
        f"{rows}</table>"
        if rows
        else '<p class="metadata">This report declares no requirements.</p>'
    )
    if gaps:
        items = "".join(
            f"<li><b>{escape_html(status.key)}</b>"
            f"{_run_suffix(status.run)}: {escape_html(status.message)}</li>"
            for status in gaps
        )
        gap_html = f'<ul class="gaps">{items}</ul>'
    else:
        gap_html = '<p class="metadata">No gaps: every element of this report rendered.</p>'
    return (
        f'\n<h2 id="coverage">Requirements and Coverage</h2>\n'
        f"{declared}\n<h3>Gaps</h3>\n{gap_html}\n"
    )


# ---------------------------------------------------------------------------
# Shared bits
# ---------------------------------------------------------------------------


def _nav(sections: Sequence[SectionBlock]) -> str:
    links = [
        '<a href="#provenance">Provenance</a>',
        '<a href="#prose">Summary</a>',
        '<a href="#acceptance">Acceptance</a>',
    ]
    links += [
        f'<a href="#{escape_html(section_anchor(section.key))}">{escape_html(section.title)}</a>'
        for section in sections
    ]
    links.append('<a href="#coverage">Requirements</a>')
    return " | ".join(links)


def _verdict_parts(verdict: str) -> tuple[str, str]:
    status_class, _ = _STATUS_ICONS.get(verdict, ("info", ""))
    return status_class, _VERDICT_TEXT.get(verdict, verdict.upper())


def _run_suffix(run: str | None) -> str:
    return f" ({escape_html(run)})" if run else ""


def _ordered_unique(values) -> list[str]:
    return list(dict.fromkeys(values))


def _og_meta(title: str, provenance: Sequence[RunProvenance], verdict_text: str) -> str:
    """Open Graph tags for rich link previews. Inert in the browser."""
    names = ", ".join(item.label for item in provenance) or "no fabrics"
    description = f"{len(provenance)} fabric(s): {names}. {verdict_text}."
    return (
        '<meta property="og:type" content="website" />\n'
        f'<meta property="og:title" content="{escape_html(title)}" />\n'
        f'<meta property="og:description" content="{escape_html(description)}" />'
    )
