"""Provenance: one run's field/value table, or one table over many runs."""

from html.parser import HTMLParser

import pytest

from fabricgym._reporting.html import _provenance_html
from fabricgym._reporting.sidecar import RunProvenance

pytestmark = pytest.mark.unit


def _run(run_id: str, **overrides: str) -> RunProvenance:
    fields = {
        "label": "rack-a",
        "run_id": run_id,
        "run_dir": run_id,
        "timestamp": f"2026-10-12T10:{run_id[-2:]}:00",
        "manifest_schema_version": "3",
        "tool_version": "0.12.0",
        "python_version": "3.13.1",
        "git_sha": "unknown",
        "workload": "acme",
        "topology_type": "rack",
    }
    fields.update(overrides)
    return RunProvenance(**fields)


class _Parsed(HTMLParser):
    """The provenance part as data: its tables (rows of cell text), its
    ``<h3>`` headings, and the text of its ``.provenance-common`` line."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self.headings: list[str] = []
        self.common = ""
        self._cell: list[str] | None = None
        self._in: str | None = None

    def handle_starttag(self, tag, attrs):  # type: ignore[no-untyped-def]
        if tag == "table":
            self.tables.append([])
        elif tag == "tr":
            self.tables[-1].append([])
        elif tag in ("td", "th"):
            self._cell = []
        elif tag == "h3":
            self._in = "h3"
            self.headings.append("")
        elif tag == "p" and ("class", "metadata provenance-common") in attrs:
            self._in = "common"

    def handle_endtag(self, tag):  # type: ignore[no-untyped-def]
        if tag in ("td", "th") and self._cell is not None:
            self.tables[-1][-1].append("".join(self._cell))
            self._cell = None
        elif tag in ("h3", "p"):
            self._in = None

    def handle_data(self, data):  # type: ignore[no-untyped-def]
        if self._cell is not None:
            self._cell.append(data)
        elif self._in == "h3":
            self.headings[-1] += data
        elif self._in == "common":
            self.common += data


def _parse(provenance: list[RunProvenance]) -> _Parsed:
    parsed = _Parsed()
    parsed.feed(_provenance_html(provenance))
    return parsed


def test_one_run_keeps_its_field_value_table():
    parsed = _parse([_run("run-01")])
    assert parsed.headings == ["rack-a"]
    [table] = parsed.tables
    assert table[0] == ["Field", "Value"]
    assert ["Run id", "run-01"] in table


def test_many_runs_share_one_table_with_a_row_per_run():
    parsed = _parse([_run(f"run-{i:02d}") for i in range(12)])
    assert parsed.headings == []
    [table] = parsed.tables
    header, *rows = table
    assert header[0] == "Run id"
    assert [row[0] for row in rows] == [f"run-{i:02d}" for i in range(12)]


def test_a_field_every_run_shares_is_stated_once_not_as_a_column():
    parsed = _parse([_run("run-01"), _run("run-02")])
    [table] = parsed.tables
    header = table[0]
    for shared in ("FabricGym version", "Python", "Workload", "Fabric", "Git sha"):
        assert shared not in header
        assert shared in parsed.common
    assert "0.12.0" in parsed.common
    assert "3.13.1" in parsed.common


def test_a_field_that_differs_between_runs_is_a_column():
    parsed = _parse([_run("run-01"), _run("run-02", tool_version="0.13.0")])
    [table] = parsed.tables
    header, first, second = table
    column = header.index("FabricGym version")
    assert (first[column], second[column]) == ("0.12.0", "0.13.0")
    assert "FabricGym version" not in parsed.common


def test_the_run_id_and_time_are_columns_even_when_they_could_be_shared():
    """Both identify a row; a table whose rows cannot be told apart is no
    use, so neither moves to the shared line."""
    same = {"timestamp": "2026-10-12T10:00:00"}
    parsed = _parse([_run("run-01", **same), _run("run-02", **same)])
    header = parsed.tables[0][0]
    assert header[:2] == ["Run id", "Recorded at"]


def test_the_run_directory_shows_only_where_it_is_not_the_run_id():
    plain = _parse([_run("run-01"), _run("run-02")])
    assert "Run directory" not in plain.tables[0][0]
    assert "Run directory" not in plain.common

    renamed = _parse([_run("run-01"), _run("run-02", run_dir="copied-run-02")])
    header, first, second = renamed.tables[0]
    column = header.index("Run directory")
    assert (first[column], second[column]) == ("run-01", "copied-run-02")
