import contextlib
import json
from pathlib import Path

import pytest

from fabricgym._reporting.workspace.guard import UnsafeQueryError, guard_sql, wrap_for_execution

pytestmark = pytest.mark.unit
CORPUS = Path(__file__).resolve().parents[4] / "tests" / "integration" / "otel" / "corpus.jsonl"

ADMITTED = [
    "SELECT 1",
    "select 1 as a",
    "WITH x AS (SELECT 1 AS a) SELECT * FROM x",
    "SELECT 1 UNION ALL SELECT 2",
    "(SELECT 1)",
    "SELECT 1;",
    "SELECT 1 ;  \n;",
    "SELECT 'a;b INTO SETTINGS $ #' AS s",
    "SELECT `weird;name` FROM t",
    'SELECT "x" FROM t',
    "SELECT 'it''s', 'a\\'b'",
    "SELECT 1 -- trailing comment ; INTO\n",
    "SELECT /* a ; b */ 1",
    "SELECT {run_ids:Array(String)}",
    "SELECT into_x, settings_y FROM t",
    "SELECT 'apply file' AS s, `apply` FROM t",
    "SELECT applyx, x_apply FROM t",
]

REJECTED = [
    ("", "empty"),
    ("   ;  ", "empty"),
    ("INSERT INTO t VALUES (1)", "SELECT or WITH"),
    ("CREATE TABLE t (a Int8) ENGINE=Memory", "SELECT or WITH"),
    ("SET readonly=0", "SELECT or WITH"),
    ("EXPLAIN SELECT 1", "SELECT or WITH"),
    ("DROP TABLE t", "SELECT or WITH"),
    ("SELECT 1; DROP TABLE t", "one statement"),
    ("SELECT (1) ; DROP TABLE t", "one statement"),
    ("SELECT 1) ; DROP TABLE t; SELECT (1", "unbalanced"),
    ("SELECT 1) UNION ALL (SELECT 2", "unbalanced"),
    ("SELECT (1", "unbalanced"),
    ("SELECT 1 INTO OUTFILE '/tmp/x.csv'", "INTO"),
    ("SELECT * FROM t SETTINGS max_execution_time = 0", "SETTINGS"),
    ("SELECT $$'$$ ; DROP TABLE t", r"'\$'"),
    ("SELECT $x$abc", r"'\$'"),
    ("SELECT 1 # comment", "'#'"),
    ("SELECT 1 /* /* */ ' */ ; DROP TABLE t", "nested"),
    (
        "SELECT 1 /* /*/ ` */ */ ) ; CREATE TABLE default.pwn (a Int8) ENGINE=Memory; SELECT * FROM (SELECT 1 -- `",
        "nested",
    ),
    ("SELECT 1 /* /*/ ` */ */ ; CREATE TABLE default.pwn2 (a Int8) ENGINE=Memory -- `", "nested"),
    ("SELECT 1 /*/ */ ; DROP TABLE t", "one statement"),
    ("SELECT \u2018a ' \u2019 ; DROP TABLE t ; SELECT '", "U\\+2018"),
    ("SELECT 1 \x00", "U\\+0000"),
    ("SELECT 1 /* never closed", "unterminated"),
    ("SELECT 'never closed", "unterminated"),
    ("SELECT `never closed", "unterminated"),
    # APPLY calls a function by its bare name, with no "(" for the call check to see.
    ("SELECT * APPLY file FROM (SELECT '/etc/hosts' AS p)", "APPLY"),
    ("SELECT * APPLY `file` FROM (SELECT '/etc/hosts' AS p)", "APPLY"),
    ("SELECT * APPLY(file) FROM (SELECT '/etc/hosts' AS p)", "APPLY"),
    ("SELECT * APPLY(file, 'x') FROM (SELECT '/etc/hosts' AS p)", "APPLY"),
    ("SELECT COLUMNS('p') APPLY file FROM (SELECT '/etc/hosts' AS p)", "APPLY"),
    ("SELECT * apply file FROM (SELECT '/etc/hosts' AS p)", "APPLY"),
    ("SELECT * Apply file FROM (SELECT '/etc/hosts' AS p)", "APPLY"),
    ("SELECT * APPLY /* c */ file FROM (SELECT '/etc/hosts' AS p)", "APPLY"),
    ("SELECT * APPLY -- c\n file FROM (SELECT '/etc/hosts' AS p)", "APPLY"),
    ("SELECT t.* APPLY length FROM (SELECT 'a' AS p) AS t", "APPLY"),
]


@pytest.mark.parametrize("sql", ADMITTED)
def test_admitted(sql):
    assert guard_sql(sql) == sql.strip().rstrip(";").strip().rstrip(";").strip()


@pytest.mark.parametrize(("sql", "rule"), REJECTED)
def test_rejected_names_the_rule(sql, rule):
    with pytest.raises(UnsafeQueryError, match=rule):
        guard_sql(sql)


def test_every_corpus_query_is_admitted():
    queries = [json.loads(line)["q"] for line in CORPUS.read_text().splitlines()]
    assert len(queries) == 25
    for q in queries:
        guard_sql(q)


def test_wrap_puts_the_query_in_a_subquery_with_cap_and_timeout():
    wrapped = wrap_for_execution("SELECT 1 -- c", row_cap=10, timeout_s=5)
    assert wrapped == ("SELECT * FROM (\nSELECT 1 -- c\n) LIMIT 11 SETTINGS max_execution_time = 5")


def test_wrap_rejects_what_the_guard_rejects():
    with pytest.raises(UnsafeQueryError):
        wrap_for_execution("SELECT 1; DROP TABLE t", row_cap=1, timeout_s=1)


def test_wrapped_queries_run_in_chdb():
    chdb = pytest.importorskip("chdb.session")
    s = chdb.Session()
    try:
        out = s.query(
            wrap_for_execution("SELECT number FROM system.numbers LIMIT 3", row_cap=2, timeout_s=5),
            "CSV",
        )
        assert str(out).split() == ["0", "1", "2"]  # cap + 1 rows: the caller detects truncation
    finally:
        s.close()


def test_a_semicolon_after_cr_in_a_line_comment_is_comment():
    # chDB ran only "SELECT 1" for this string, so the guard admits it.
    sql = "SELECT 1 --\r; DROP TABLE t"
    assert guard_sql(sql) == sql


# Each probe hides a ';' from a guard that lexes differently from ClickHouse.
# `wrapped` says which text proves the danger in chDB: True means the probe only
# creates its table inside wrap_for_execution's shape (its ')' closes the wrapper's
# '('); False means it creates the table run bare. `table` is the table it creates.
_CT = "CREATE TABLE default.pwn (a Int8) ENGINE=Memory"
DANGEROUS_PROBES = [
    # Overlapping nested comment: ClickHouse reads `/*/` as an opener then `*/`.
    pytest.param(
        f"SELECT 1 /* /*/ ` */ */ ) ; {_CT}; SELECT * FROM (SELECT 1 -- `",
        True,
        "pwn",
        "nested",
        id="overlap-wrapped",
    ),
    pytest.param(
        "SELECT 1 /* /*/ ` */ */ ; CREATE TABLE default.pwn2 (a Int8) ENGINE=Memory -- `",
        False,
        "pwn2",
        "nested",
        id="overlap-raw",
    ),
    # `--` ends at "\n" only, not "\r": the quote after "\r" is still comment.
    pytest.param(
        f"SELECT 1 --\r'\n) ; {_CT}; SELECT * FROM (SELECT 1 --'",
        True,
        "pwn",
        "unbalanced",
        id="cr-quote-wrapped",
    ),
    pytest.param(
        f"SELECT 1 --\r'\n; {_CT}; SELECT 1 --'", False, "pwn", "one statement", id="cr-quote-raw"
    ),
    pytest.param(
        f"SELECT 1 --\r`\n; {_CT}; SELECT 1 --`",
        False,
        "pwn",
        "one statement",
        id="cr-backtick-raw",
    ),
    # ClickHouse reads U+2018/U+2019 as string quotes.
    pytest.param(
        f"SELECT \u2018a ' \u2019 ; {_CT}; SELECT '", False, "pwn", "U\\+2018", id="curly-quote-raw"
    ),
    # ClickHouse also reads `//` as a line comment (to "\n").
    pytest.param(
        f"SELECT 1 // '\n) ; {_CT}; SELECT * FROM (SELECT 1 // '",
        True,
        "pwn",
        "'//'",
        id="slash-quote-wrapped",
    ),
    pytest.param(f"SELECT 1 // '\n; {_CT}; SELECT '", False, "pwn", "'//'", id="slash-quote-raw"),
    pytest.param(
        f"SELECT 1 // `\n; {_CT}; SELECT `", False, "pwn", "'//'", id="slash-backtick-raw"
    ),
]


@pytest.mark.parametrize(("sql", "wrapped", "table", "rule"), DANGEROUS_PROBES)
def test_probe_is_dangerous_when_run_and_refused_by_the_guard(sql, wrapped, table, rule):
    chdb = pytest.importorskip("chdb.session")
    s = chdb.Session()
    try:
        # What an unguarded caller would run: the bare string, or the wrapper's text.
        executed = (
            f"SELECT * FROM (\n{sql}\n) LIMIT 11 SETTINGS max_execution_time = 5"
            if wrapped
            else sql
        )
        with contextlib.suppress(Exception):  # the trailing statement may be unterminated
            s.query(executed, "CSV")
        made = str(
            s.query(
                f"SELECT count() FROM system.tables WHERE database = 'default' AND name = '{table}'",
                "CSV",
            )
        )
        assert made.split()[-1] == "1", "the probe must create a table when run unguarded"
        s.query(f"DROP TABLE default.{table}")
        with pytest.raises(UnsafeQueryError, match=rule):
            guard_sql(sql)
        with pytest.raises(UnsafeQueryError, match=rule):
            wrap_for_execution(sql, row_cap=10, timeout_s=5)
    finally:
        s.close()


ALLOWLIST_REJECTED = [
    ("SELECT 1e-- 1 ; CREATE TABLE default.pwn (a Int8) ENGINE=Memory", "exponent"),
    ("SELECT 1E-- 1", "exponent"),
    ("SELECT 0x1p-- 1", "exponent"),
    ("SELECT 1.5e--x", "exponent"),
    ("SELECT 1 // x", "'//'"),
    ("SELECT 1 @ 2", "'@'"),
    ("SELECT 1 ^ 2", r"'\^'"),
    ("SELECT 1 ? 2", r"'\?'"),
    ("SELECT 1 \\ 2", r"'\\\\'"),
    ("SELECT 1 & 2", "'&'"),
    ("SELECT 1 ~ 2", "'~'"),
    ("SELECT 1\x7f", "U\\+007F"),
]


@pytest.mark.parametrize(("sql", "rule"), ALLOWLIST_REJECTED)
def test_allowlist_rejections(sql, rule):
    with pytest.raises(UnsafeQueryError, match=rule):
        guard_sql(sql)
    with pytest.raises(UnsafeQueryError, match=rule):
        wrap_for_execution(sql, row_cap=10, timeout_s=5)


ALLOWLIST_ADMITTED = [
    "SELECT 1e5, 1e+5, 1e-5, 0x1p-3, 2 - -1, 4 / 2, 5 % 2, 'a' || 'b'",
    "SELECT a::Int8, [1, 2][1], x -> x + 1, a <= b, a != b, a <> b, a >= b, a = b",
    "SELECT 1 e -- c",
    "SELECT /* // */ 1",
    "SELECT 'a // b' -- // c\n",
]


@pytest.mark.parametrize("sql", ALLOWLIST_ADMITTED)
def test_allowlist_admits_ordinary_sql(sql):
    assert guard_sql(sql) == sql.strip()
