"""Guarded SQL calls no table function and no file-, dictionary- or
network-reading function, so it reaches only the workspace's tables over the
results tree (docs/site/contributing/design/runs-workspace.md#sql-guard)."""

import importlib.metadata
import sys

import pytest

from fabricgym._reporting.workspace.guard import (
    AI_FUNCTIONS,
    DICTIONARY_FUNCTIONS,
    TABLE_FUNCTIONS,
    UnsafeQueryError,
    guard_sql,
    wrap_for_execution,
)

pytestmark = pytest.mark.unit

CALLS = {
    "file": "file('/etc/hosts', LineAsString)",
    "url": "url('http://127.0.0.1:1/', LineAsString)",
    "s3": "s3('http://127.0.0.1:1/b/k', LineAsString)",
    "remote": "remote('127.0.0.1:1', system.one)",
    "executable": "executable('cat /etc/hosts', LineAsString)",
    # In the Linux build of chDB only, and left out of a list generated on macOS.
    "deltaLakeLocal": "deltaLakeLocal('/etc')",
    "hdfs": "hdfs('hdfs://127.0.0.1:1/x', LineAsString)",
}
POSITIONS = {
    "from": "SELECT * FROM {call}",
    "join": "SELECT * FROM run.runs AS r JOIN {call} AS f ON 1 = 1",
    "comma": "SELECT * FROM run.runs, {call}",
    "subquery": "SELECT * FROM (SELECT * FROM {call}) AS f",
    "in": "SELECT 1 WHERE 'x' IN (SELECT * FROM {call})",
}


def _odd_case(call: str) -> str:
    name, rest = call.split("(", 1)
    return "".join(c.upper() if i % 2 else c for i, c in enumerate(name)) + "(" + rest


def _commented(call: str) -> str:
    name, rest = call.split("(", 1)
    return f"{name} /* c */ \n -- c\n (" + rest


@pytest.mark.parametrize("position", POSITIONS)
@pytest.mark.parametrize("function", CALLS)
@pytest.mark.parametrize("spelling", ["plain", "odd case", "commented"])
def test_table_functions_are_refused_everywhere(function, position, spelling):
    call = {"plain": str, "odd case": _odd_case, "commented": _commented}[spelling](CALLS[function])
    with pytest.raises(UnsafeQueryError, match="table function"):
        guard_sql(POSITIONS[position].format(call=call))


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT file('/etc/hosts')",
        "SELECT length(file('/etc/hosts')) AS n",
        "SELECT arrayMap(x -> file(x), ['/etc/hosts'])",
        "SELECT FILE ('/etc/hosts')",
    ],
)
def test_scalar_file_is_refused(sql):
    with pytest.raises(UnsafeQueryError, match="(?i)'file'"):
        guard_sql(sql)


@pytest.mark.parametrize(
    "sql",
    [
        # Quoted `file` is refused by name before its "(" (see below).
        "SELECT * FROM `numbers`(10)",
        'SELECT * FROM "numbers"(10)',
        "SELECT `length`('a')",
    ],
)
def test_a_quoted_name_cannot_be_called(sql):
    with pytest.raises(UnsafeQueryError, match="quoted name"):
        guard_sql(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT getServerSetting('path')",
        "SELECT GETSERVERSETTING('tmp_path')",
        "SELECT arrayMap(x -> getServerSetting(x), ['path'])",
    ],
)
def test_server_settings_are_refused(sql):
    # Their values include the engine's paths on the host, which a viewer of a
    # shared workspace (the Studio lab browser) has no business reading.
    with pytest.raises(UnsafeQueryError, match="(?i)getServerSetting"):
        guard_sql(sql)


@pytest.mark.parametrize("name", ["dictGet", "dictGetString", "dictHas", "dictIsIn"])
def test_dictionary_functions_are_refused(name):
    with pytest.raises(UnsafeQueryError, match=name):
        guard_sql(f"SELECT {name}('d', 'attr', 1)")


@pytest.mark.parametrize("name", ["naiveBayesClassifier", "naiveBayesClassifierWithProb"])
def test_dictionary_reading_classifiers_are_refused(name):
    with pytest.raises(UnsafeQueryError, match=name):
        guard_sql(f"SELECT {name}('d', 'text')")


@pytest.mark.parametrize("name", sorted(AI_FUNCTIONS))
def test_ai_functions_are_refused(name):
    with pytest.raises(UnsafeQueryError, match=f"network function '{name}'"):
        guard_sql(f"SELECT {name}('prompt')")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT aigenerate('prompt')",
        "SELECT AIGENERATE /* c */ ('prompt')",
        "SELECT run_id FROM run.runs WHERE aiFilter(run_id, 'is it good')",
        "SELECT arrayMap(aiEmbed, ['text'])",
    ],
)
def test_ai_functions_are_refused_in_any_spelling(sql):
    with pytest.raises(UnsafeQueryError, match="(?i)network function 'aI"):
        guard_sql(sql)


# A higher-order function takes a function by its bare (or quoted) name, with no
# "(" for the call check to see, so these names are refused wherever they appear.
X = "(SELECT ['/etc/hosts'] AS x)"


@pytest.mark.parametrize(
    ("sql", "rule"),
    [
        (f"SELECT arrayMap(file, x) FROM {X}", "'file'"),
        (f"SELECT arrayMap(FILE, x) FROM {X}", "(?i)'file'"),
        (f"SELECT arrayMap(`file`, x) FROM {X}", "'file'"),
        (f'SELECT arrayMap("file", x) FROM {X}', "'file'"),
        (f"SELECT arrayMap((file), x) FROM {X}", "'file'"),
        (f"SELECT arrayMap(file /* c */, x) FROM {X}", "'file'"),
        (f"SELECT arrayFold(file, x, '') FROM {X}", "'file'"),
        ("SELECT mapApply(file, map('/etc/hosts', 'b'))", "'file'"),
        ("SELECT arrayMap(dictGet, ['d'], ['a'], [1])", "dictionary function 'dictGet'"),
        ("SELECT arrayMap(`aiGenerate`, ['p'])", "network function 'aiGenerate'"),
        (f"SELECT arrayMap(`fi\\x6Ce`, x) FROM {X}", "backslash"),
        ('SELECT "a\\"b" FROM t', "backslash"),
    ],
)
def test_refused_functions_cannot_be_passed_by_name(sql, rule):
    with pytest.raises(UnsafeQueryError, match=rule):
        guard_sql(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT run_id FROM run.runs",
        "SELECT count() AS n FROM otel.otel_metrics_gauge",
        "SELECT * FROM run.runs WHERE has({run_ids:Array(String)}, run_id)",
        "SELECT 'file(/etc/hosts)' AS s",  # inside a string
        "SELECT 1 AS file",  # a name, not a call
        "SELECT x.file FROM (SELECT 1 AS file) AS x",
        "SELECT t.`file` FROM (SELECT 1 AS `file`) AS t",
        "SELECT arrayMap(length, ['a']), arrayMap(x -> x + 1, [1])",
        "SELECT 'arrayMap(file, x)' AS s, `a``b` FROM t",
        "SELECT (1 + 2) * 3",
        "SELECT tuple(1, 2).1",
        "SELECT 1 WHERE 1 IN (1, 2)",
    ],
)
def test_ordinary_calls_and_names_are_admitted(sql):
    assert guard_sql(sql)


def test_name_lists_match_the_pinned_chdb():
    chdb = pytest.importorskip("chdb.session")
    version = importlib.metadata.version("chdb")
    core = importlib.metadata.version("chdb-core")  # the engine: it holds the names
    s = chdb.Session()
    try:
        tables = set(
            str(s.query("SELECT name FROM system.table_functions", "CSV")).replace('"', "").split()
        )

        def names(where: str) -> set[str]:
            out = s.query(f"SELECT name FROM system.functions WHERE {where}", "CSV")
            return set(str(out).replace('"', "").split())

        dicts = names("name LIKE 'dict%' OR name LIKE 'naiveBayesClassifier%'")
        # The AI category, and the aliases (AIGenerate, ...) that point into it.
        ai = names(
            "categories = 'AI' OR alias_to IN "
            "(SELECT name FROM system.functions WHERE categories = 'AI')"
        )
        # Of the table functions only these are scalars too, and of them only
        # file reads anything: the reason the guard refuses "file" by bare name.
        scalar_tables = names("name IN (SELECT name FROM system.table_functions)")
    finally:
        s.close()
    hint = (
        f"chDB {version} (chdb-core {core}) differs from the guard's lists: "
        "regenerate them in guard.py"
    )
    # Every table function this build has is refused; the list is the Linux
    # build's, a superset of macOS's, so only Linux (CI) compares it exactly.
    assert tables <= set(TABLE_FUNCTIONS), hint
    if sys.platform == "linux":
        assert tables == set(TABLE_FUNCTIONS), hint
    assert dicts == set(DICTIONARY_FUNCTIONS), hint
    assert ai == set(AI_FUNCTIONS), hint
    assert scalar_tables == {"file", "format", "fuzzQuery"}, hint


def test_every_core_panel_passes_the_guard():
    from fabricgym._reporting.panels_core import PANELS

    for panel in PANELS:
        assert guard_sql(panel.sql), panel.id


# -- differential: nothing admitted reads /etc/hosts ----------------------------

HOSTS_PROBES = [
    "SELECT * FROM file('/etc/hosts', LineAsString)",
    "SELECT * FROM `file`('/etc/hosts', LineAsString)",
    "SELECT * FROM \"file\"('/etc/hosts', LineAsString)",
    "SELECT * FROM file/**/('/etc/hosts', LineAsString)",
    "SELECT * FROM file\n('/etc/hosts', LineAsString)",
    "SELECT file('/etc/hosts')",
    "SELECT file(concat('/etc/', 'hosts'))",
    "SELECT file((SELECT '/etc/hosts'))",
    "WITH '/etc/hosts' AS p SELECT file(p)",
    "SELECT * FROM fileCluster('default', '/etc/hosts', LineAsString)",
    "SELECT * FROM filesystem('/etc') WHERE name = 'hosts'",
    "SELECT * FROM executable('cat /etc/hosts', LineAsString)",
    "SELECT * FROM merge('system', '.*') LIMIT 1",
    "SELECT * FROM input('x String')",
    "SELECT * FROM view(SELECT * FROM file('/etc/hosts', LineAsString))",
    "SELECT * FROM (SELECT 1) AS a, file('/etc/hosts', LineAsString)",
    # APPLY and higher-order functions call a function given by name alone.
    "SELECT * APPLY file FROM (SELECT '/etc/hosts' AS p)",
    "SELECT * APPLY `file` FROM (SELECT '/etc/hosts' AS p)",
    "SELECT * APPLY \"file\" FROM (SELECT '/etc/hosts' AS p)",
    "SELECT * APPLY(file) FROM (SELECT '/etc/hosts' AS p)",
    "SELECT * APPLY(file, 'x') FROM (SELECT '/etc/hosts' AS p)",
    "SELECT COLUMNS('p') APPLY file FROM (SELECT '/etc/hosts' AS p)",
    "SELECT * apply file FROM (SELECT '/etc/hosts' AS p)",
    "SELECT * ApPlY file FROM (SELECT '/etc/hosts' AS p)",
    "SELECT * APPLY /* c */ file FROM (SELECT '/etc/hosts' AS p)",
    "SELECT * APPLY -- c\n file FROM (SELECT '/etc/hosts' AS p)",
    "SELECT t.* APPLY file FROM (SELECT '/etc/hosts' AS p) AS t",
    "SELECT * APPLY `fi\\x6Ce` FROM (SELECT '/etc/hosts' AS p)",
    f"SELECT arrayMap(file, x) FROM {X}",
    f"SELECT arrayMap(`file`, x) FROM {X}",
    f'SELECT arrayMap("file", x) FROM {X}',
    f"SELECT arrayMap(`fi\\x6Ce`, x) FROM {X}",
    f"SELECT arrayMap((file), x) FROM {X}",
    f"SELECT arrayMap(file /* c */, x) FROM {X}",
    "SELECT arrayMap(file, ['/etc/hosts'])",
]


def _hosts_markers() -> list[str]:
    with open("/etc/hosts", encoding="utf-8", errors="replace") as fh:
        return [line.strip() for line in fh if len(line.strip()) >= 6][:5]


@pytest.mark.parametrize("sql", HOSTS_PROBES)
def test_no_admitted_query_reads_etc_hosts(sql):
    chdb = pytest.importorskip("chdb.session")
    markers = _hosts_markers()
    if not markers:
        pytest.skip("/etc/hosts has no distinctive lines")
    s = chdb.Session()
    try:
        # The probe is dangerous: unguarded, the plain form reads the file.
        if sql == HOSTS_PROBES[0]:
            raw = str(s.query(sql, "CSV"))
            assert any(m in raw for m in markers)
        try:
            wrapped = wrap_for_execution(sql, row_cap=10, timeout_s=5)
        except UnsafeQueryError:
            return
        try:
            out = str(s.query(wrapped, "CSV"))
        except Exception:
            return
        assert not any(m in out for m in markers), sql
    finally:
        s.close()
