# tests/unit/reporting/workspace/test_guard_table_positions.py
"""A call in a table position is refused whatever the function's name.

The guard's frozen ``TABLE_FUNCTIONS`` list can miss a name (a platform's
build, a chDB upgrade). These tests take ``numbers`` off the list, as a
stand-in for a table function the list does not name, and check that every
table position chDB accepts still refuses it."""

import pytest

from fabricgym._reporting.roles import RoleRegistry
from fabricgym._reporting.sources import SourceRegistry
from fabricgym._reporting.workspace import guard
from fabricgym._reporting.workspace.guard import UnsafeQueryError, refuse_table_function_calls
from fabricgym._reporting.workspace.query import QueryError, QueryService
from fabricgym._reporting.workspace.workspace import SqlWorkspace

pytestmark = pytest.mark.unit
pytest.importorskip("chdb")


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "_TABLE_FUNCTIONS_UPPER", guard._TABLE_FUNCTIONS_UPPER - {"NUMBERS"})
    ws = SqlWorkspace(tmp_path, source_registry=SourceRegistry(), role_registry=RoleRegistry())
    svc = QueryService(ws, timeout_s=5, row_cap=5)
    yield svc
    svc.close()


# Every place chDB reads a table expression, as probed on the pinned chDB.
TABLE_POSITIONS = [
    "SELECT * FROM numbers(3)",
    "SELECT * FROM numbers /* c */ (3)",
    "SELECT * FROM numbers -- c\n(3)",
    "SELECT * FROM run.runs AS r, numbers(3) AS n",
    "SELECT * FROM run.runs AS r, run.runs AS s, numbers(3) AS n",
    "SELECT * FROM run.runs AS r JOIN numbers(3) AS n ON 1",
    "SELECT * FROM run.runs AS r GLOBAL ANY LEFT JOIN numbers(3) AS n ON n.number = 1",
    "SELECT * FROM run.runs AS r PASTE JOIN numbers(3)",
    # A comma after a JOIN's ON expression starts another table.
    "SELECT * FROM run.runs AS r JOIN run.runs AS s ON 1 = 1, numbers(3) AS n",
    # A clause keyword can be an identifier inside the FROM clause.
    "SELECT * FROM run.runs AS r JOIN run.runs AS s ON 1 = where, numbers(3) AS n",
    "SELECT * FROM run.runs select, numbers(3) AS n",
    # `array JOIN` here is an alias or a column, then an ordinary JOIN.
    "SELECT * FROM run.runs AS array JOIN numbers(3) AS n ON 1",
    "SELECT * FROM run.runs AS r JOIN run.runs AS s ON 1 = array JOIN numbers(3) AS n ON 1",
    # A parenthesised table list, including one chDB reads instead of a subquery.
    "SELECT * FROM (run.runs AS r, numbers(3) AS n)",
    "SELECT * FROM (select, numbers(3) AS n)",
    "select, numbers(3) AS n",
    "with AS x, numbers(3) AS n",
    # Nested queries.
    "SELECT (SELECT count() FROM numbers(3))",
    "SELECT 1 WHERE EXISTS (SELECT 1 FROM numbers(3))",
    "SELECT 1 WHERE 1 IN (SELECT number FROM numbers(3))",
    "WITH q AS (SELECT * FROM numbers(3)) SELECT * FROM q",
    "SELECT 1 UNION ALL SELECT number FROM numbers(3)",
    "SELECT * FROM (FROM numbers(3) SELECT number)",
]


@pytest.mark.parametrize("sql", TABLE_POSITIONS)
def test_an_unlisted_table_function_is_refused_in_every_table_position(service, sql):
    with pytest.raises(QueryError) as info:
        service.query(sql)
    assert info.value.kind == "refused"
    assert "table function 'numbers' is not allowed" in str(info.value)


# Calls that are not in a table position, and table positions without a call.
ADMITTED = [
    ("SELECT x FROM (SELECT [1, 2] AS arr) ARRAY JOIN arrayEnumerate(arr) AS x", [1, 2]),
    (
        "SELECT e AS x FROM (SELECT [1, 2] AS arr) LEFT ARRAY JOIN arr AS e, arrayEnumerate(arr) AS i",
        [1, 2],
    ),
    ("WITH q AS (SELECT 1 AS x) SELECT x FROM q", [1]),
    ("SELECT x FROM (SELECT 1 AS x) AS a JOIN (SELECT 1 AS y) AS b ON a.x = b.y", [1]),
    ("SELECT x FROM (SELECT 1 AS x) AS a, (SELECT 2 AS y) AS b", [1]),
    ("SELECT toUInt8(extract(DAY FROM toDate('2026-01-02'))) AS x", [2]),
    ("SELECT number AS x FROM system.numbers LIMIT 2", [0, 1]),
]


@pytest.mark.parametrize(("sql", "xs"), ADMITTED)
def test_calls_outside_table_positions_are_admitted(service, sql, xs):
    rows = service.query(sql).table.to_pylist()
    assert [row["x"] for row in rows] == xs


# The check reads chDB's EXPLAIN AST rows, one per node, indented one space per level.
def _rows(*lines: str) -> list[str]:
    return list(lines)


def test_a_table_identifier_or_subquery_passes():
    refuse_table_function_calls(
        _rows(
            "SelectWithUnionQuery (children 1)",
            " TableExpression (children 1)",
            "  TableIdentifier run.runs",
            " TableExpression (children 1)",
            "  Subquery (children 1)",
        )
    )


def test_a_function_in_a_table_expression_is_refused_by_name():
    with pytest.raises(UnsafeQueryError, match="table function 'anyNewName' is not allowed"):
        refuse_table_function_calls(
            _rows(" TableExpression (children 1)", "  Function anyNewName (alias n) (children 1)")
        )


@pytest.mark.parametrize(
    "child",
    [
        "  Identifier x",  # any kind but the two allowed
        "   TableIdentifier x",  # not a direct child
        " TableIdentifier x",  # a sibling, not a child
    ],
)
def test_anything_else_in_a_table_expression_is_refused(child):
    with pytest.raises(UnsafeQueryError, match="table expression"):
        refuse_table_function_calls(_rows(" TableExpression (children 1)", child))


def test_a_table_expression_with_no_child_row_is_refused():
    with pytest.raises(UnsafeQueryError, match="table expression"):
        refuse_table_function_calls(_rows(" TableExpression (children 1)"))


def test_user_text_inside_a_row_cannot_fake_a_child():
    # A name containing a newline stays inside its own row: the real first child
    # row still decides.
    with pytest.raises(UnsafeQueryError, match="table function 'f'"):
        refuse_table_function_calls(
            _rows(" TableExpression (children 1)", "  Function f (alias `a\n  TableIdentifier t`)")
        )


def _explain_rows(session, sql: str) -> list[str]:
    """chDB's EXPLAIN AST of ``sql`` as the service runs it, placeholders bound."""
    import pyarrow as pa

    from fabricgym._reporting.workspace.guard import EXPLAIN_AST_PREFIX, wrap_for_execution
    from fabricgym._reporting.workspace.query import _PARAM, encode_params

    def dummy(kind: str) -> str | int | list[str]:
        return [] if kind.startswith("Array") else "" if kind == "String" else 0

    params = {m.group(1): dummy(m.group(0)[len(m.group(1)) + 2 : -1]) for m in _PARAM.finditer(sql)}
    raw = session.query(
        EXPLAIN_AST_PREFIX + wrap_for_execution(sql, row_cap=10, timeout_s=5),
        "Arrow",
        params=encode_params(params),
    )
    return [
        str(r) for r in pa.ipc.open_file(pa.BufferReader(raw.bytes())).read_all()[0].to_pylist()
    ]


def test_every_corpus_query_and_core_panel_passes_the_table_position_check():
    import json
    from pathlib import Path

    import chdb.session

    from fabricgym._reporting.panels_core import PANELS

    corpus = Path(__file__).resolve().parents[4] / "tests" / "integration" / "otel" / "corpus.jsonl"
    queries = [json.loads(line)["q"] for line in corpus.read_text().splitlines()]
    assert len(queries) == 25
    s = chdb.session.Session()
    try:
        for sql in [*queries, *(panel.sql for panel in PANELS)]:
            rows = _explain_rows(s, sql)
            assert any(r.lstrip().startswith("TableExpression") for r in rows), sql
            refuse_table_function_calls(rows)
    finally:
        s.close()
