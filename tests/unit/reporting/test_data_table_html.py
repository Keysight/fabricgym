"""A report's TableSpec as an HTML table: highlights, the Noted column, long tables."""

import pytest

from fabricgym._reporting.html import LONG_TABLE_ROWS, DataTableBlock, _data_table_html
from fabricgym._reporting.render.table_cells import Cell, TableCells
from tests.unit.reporting.html_tables import DataTables as _Parsed
from tests.unit.reporting.html_tables import tables_under

pytestmark = pytest.mark.unit


def _cells(n: int, flagged: dict[int, str] | None = None, fill: str | None = None) -> TableCells:
    flagged = flagged or {}
    rows = [
        [
            Cell(f"r{i}"),
            Cell(f"{i}.0", fill=fill, flagged=i in flagged, reason=flagged.get(i, "")),
        ]
        for i in range(n)
    ]
    return TableCells(["Run", "Value"], rows)


def _render(cells: TableCells, placeholder: str = "") -> _Parsed:
    block = DataTableBlock(id="t", heading="T", cells=cells, placeholder=placeholder)
    parsed = _Parsed()
    parsed.feed(_data_table_html(block, "T"))
    return parsed


def _body(table: dict) -> list[list[dict]]:
    rows: list[list[dict]] = table["rows"]
    return rows[1:]


def test_a_short_table_is_one_table_with_every_row():
    parsed = _render(_cells(3))
    [table] = parsed.tables
    assert not table["collapsed"]
    assert [c["text"] for c in table["rows"][0]] == ["Run", "Value"]
    assert [row[0]["text"] for row in _body(table)] == ["r0", "r1", "r2"]
    assert parsed.summary == ""


def test_only_flagged_cells_carry_the_highlight_and_their_reason():
    parsed = _render(_cells(3, {1: "above the baseline range"}))
    [table] = parsed.tables
    marked = [
        (r, c)
        for r, row in enumerate(_body(table))
        for c, cell in enumerate(row)
        if "noteworthy" in cell["classes"]
    ]
    assert marked == [(1, 1)]
    assert _body(table)[1][1]["title"] == "above the baseline range"


def test_reasons_get_a_noted_column_only_when_some_row_has_one():
    with_reason = _render(_cells(3, {1: "slow"})).tables[0]
    assert with_reason["rows"][0][-1]["text"] == "Noted"
    assert [row[-1]["text"] for row in _body(with_reason)] == ["", "slow", ""]
    without = _render(_cells(3, {1: ""})).tables[0]
    assert [c["text"] for c in without["rows"][0]] == ["Run", "Value"]


def test_a_long_table_leads_with_its_flagged_rows_and_collapses_the_rest():
    n = LONG_TABLE_ROWS + 5
    parsed = _render(_cells(n, {3: "a", 17: "b"}))
    lead, whole = parsed.tables
    assert not lead["collapsed"] and whole["collapsed"]
    assert [row[0]["text"] for row in _body(lead)] == ["r3", "r17"]
    assert [row[0]["text"] for row in _body(whole)] == [f"r{i}" for i in range(n)]
    assert parsed.summary == f"{n} rows · 2 highlighted"


def test_a_long_table_with_nothing_flagged_leads_with_its_first_rows():
    n = LONG_TABLE_ROWS + 5
    parsed = _render(_cells(n))
    lead, whole = parsed.tables
    assert [row[0]["text"] for row in _body(lead)] == [f"r{i}" for i in range(LONG_TABLE_ROWS)]
    assert len(_body(whole)) == n
    assert parsed.summary == f"{n} rows · none highlighted"


def test_a_table_exactly_at_the_limit_is_not_collapsed():
    parsed = _render(_cells(LONG_TABLE_ROWS))
    assert len(parsed.tables) == 1 and not parsed.tables[0]["collapsed"]


def test_cell_text_and_reasons_are_escaped():
    cells = TableCells(
        ["<b>Run</b>"],
        [[Cell("<script>x</script>", flagged=True, reason='"><img src=x>')]],
    )
    html = _data_table_html(DataTableBlock(id="t", heading="T", cells=cells), "T")
    assert "<script>" not in html and "<img" not in html and "<b>Run" not in html
    parsed = _Parsed()
    parsed.feed(html)
    cell = _body(parsed.tables[0])[0][0]
    assert cell["text"] == "<script>x</script>"
    assert cell["title"] == '"><img src=x>'


def test_a_threshold_fill_is_kept_on_a_highlighted_cell():
    parsed = _render(_cells(2, {0: "x"}, fill="#e8f5e9"))
    cell = _body(parsed.tables[0])[0][1]
    assert "noteworthy" in cell["classes"]
    assert cell["style"] == "background:#e8f5e9"


def test_a_table_with_no_rows_shows_its_placeholder_under_the_header():
    parsed = _render(TableCells(["Run"], []), placeholder="No T5 run in this set.")
    assert len(parsed.tables) == 1 and _body(parsed.tables[0]) == []
    assert parsed.placeholder == "No T5 run in this set."


def _table_report(**spec_fields):
    from fabricgym._domain.visualization import TableColumnSpec, TableSpec
    from fabricgym._reporting.report import Chart, Report, Section

    spec = TableSpec(
        title="Rate table",
        source="fabricgym.interface_rates",
        columns=[
            TableColumnSpec(col="fabric", label="Fabric"),
            TableColumnSpec(col="rate_gbps", label="Rate", format=".1f"),
        ],
        **spec_fields,
    )
    return Report(
        id="test.table",
        title="Table report",
        sections=[
            Section(
                key="tables",
                title="Tables",
                per_fabric=False,
                charts=[Chart(id="rate_table", chart=spec, placeholder="No rate rows.")],
            )
        ],
    )


def test_a_report_draws_its_table_as_html_and_keeps_the_table_digest(sample_run, tmp_path):
    from fabricgym._reporting.generate import generate

    res = generate(_table_report(), [sample_run], output_dir=tmp_path)
    html = res.html_path.read_text()
    section = html.split('id="section-tables"')[1]
    assert 'class="data-table"' in section
    assert "<img" not in section  # no PNG of a Plotly table in a static report
    assert res.figure_digest["rate_table"]["kinds"] == ["table"]


def test_a_report_table_emptied_by_its_filter_shows_its_placeholder(sample_run, tmp_path):
    """The header stays, so the reader sees which table is empty, and the
    chart's placeholder says why -- not a blank figure."""
    from fabricgym._reporting.generate import generate

    report = _table_report(where={"fabric": "no-such-fabric"})
    html = generate(report, [sample_run], output_dir=tmp_path).html_path.read_text()
    [table] = tables_under(html, "Rate table")
    assert [c["text"] for c in table["rows"][0]] == ["Fabric", "Rate"]
    assert _body(table) == []
    parsed = _Parsed()
    parsed.feed(html.split("<h4>Rate table</h4>", 1)[1])
    assert parsed.placeholder == "No rate rows."
