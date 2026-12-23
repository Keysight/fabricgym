"""A ``TableSpec``'s cells: text, threshold fill and highlight, for either renderer.

The Plotly table (``chart_renderer``, kept for the figure digest and for
callers that want a figure) and a report's HTML table (``html``) draw the
same cells, so both read them from here rather than formatting twice.
Nothing here judges a cell: a highlight is the source's flag, carried
through.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from fabricgym._domain.visualization import TableSpec, ThresholdStylingSpec
from fabricgym._reporting.render.chart_renderer import _apply_where, _require_columns

MISSING = "—"
"""What a null cell reads as."""


@dataclass(frozen=True)
class Cell:
    text: str
    fill: str | None = None  # a threshold band's colour, else none
    flagged: bool = False
    reason: str = ""


@dataclass(frozen=True)
class TableCells:
    labels: list[str]
    rows: list[list[Cell]]

    def flagged_rows(self) -> list[int]:
        return [i for i, row in enumerate(self.rows) if any(c.flagged for c in row)]

    def reasons(self, row: int) -> list[str]:
        """The row's distinct reasons, in column order."""
        return list(dict.fromkeys(c.reason for c in self.rows[row] if c.flagged and c.reason))


def table_cells(spec: TableSpec, df: pd.DataFrame) -> TableCells:
    """``spec``'s cells over ``df``, after its ``where`` filter."""
    df = _apply_where(spec, df)
    needed = [c.col for c in spec.columns]
    if spec.threshold_styling is not None:
        needed.append(spec.threshold_styling.column)
    for h in spec.highlights:
        needed.append(h.flag)
        if h.reason:
            needed.append(h.reason)
    _require_columns(df, list(dict.fromkeys(needed)), f"TableSpec({spec.title!r})")

    by_column = {h.column: h for h in spec.highlights}
    styled = spec.threshold_styling
    rows = []
    for record in df.to_dict("records"):
        row = []
        for column in spec.columns:
            value = record[column.col]
            fill = (
                threshold_color(value, styled)
                if styled is not None and styled.column == column.col
                else None
            )
            highlight = by_column.get(column.col)
            flagged = highlight is not None and _true(record[highlight.flag])
            reason = (
                _text(record[highlight.reason])
                if flagged and highlight is not None and highlight.reason
                else ""
            )
            row.append(Cell(format_cell(value, column.format), fill, flagged, reason))
        rows.append(row)
    return TableCells([c.label for c in spec.columns], rows)


def format_cell(value: object, format_spec: str | None) -> str:
    if _missing(value):
        return MISSING
    if format_spec:
        try:
            return format(float(value), format_spec)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            pass
    return str(value)


def threshold_color(value: object, styling: ThresholdStylingSpec) -> str | None:
    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    for band in sorted(styling.bands, key=lambda b: b.min, reverse=True):
        if v >= band.min:
            return band.color
    return None


def _missing(value: object) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))  # type: ignore[call-overload]
    except (TypeError, ValueError):  # a list or array cell is not missing
        return False


def _true(value: object) -> bool:
    """A flag: missing reads as not flagged, never as an error."""
    return not _missing(value) and bool(value)


def _text(value: object) -> str:
    return "" if _missing(value) else str(value)
