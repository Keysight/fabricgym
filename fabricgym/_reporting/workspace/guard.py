"""The SQL guard (docs/site/contributing/design/runs-workspace.md#sql-guard).

chDB's settings cannot keep user SQL read-only. ``readonly=1`` also refuses
reads through the file()-backed views. ``readonly=2`` still runs ``INSERT
INTO FUNCTION file()``. Query-level ``SETTINGS`` can lift either, and
``session.query`` runs every statement of a ``;``-separated string. So the
guard lexes the string and admits one ``SELECT``.

Calls are checked too: no table function (``file()``, ``url()``, ``s3()``,
``remote()``, ``executable()`` and the rest), no dictionary function, no
``ai*`` function (each sends its text to an LLM provider), and no quoted
identifier as a function name, so guarded SQL reaches only the workspace's
tables. A computed path (``concat``, a subquery) cannot slip past because the
call itself is refused, whatever its argument.

Those names come from a frozen list, so a table function the list misses would
pass the lexer. ``refuse_table_function_calls`` closes that class for every
query the service runs: it reads chDB's own parse of the wrapped query and
admits only a table name or a subquery in a table position, whatever a
function there is called. A lexer cannot find every table position itself: a
clause keyword can be an identifier inside a FROM clause, and a parenthesised
list that fails to parse as a subquery is read as a list of tables.

ClickHouse also calls a function given by name alone, with no ``(``: the
``APPLY`` column transformer (``SELECT * APPLY file``) and higher-order
functions (``arrayMap(file, paths)``). So the word ``APPLY`` is refused, and
the scalars that read outside the workspace (``file``, the dictionary and
``ai*`` functions) are refused wherever their name appears, bare or quoted,
except as a qualified name (``t.file``) or an alias (``AS file``). A quoted
identifier may not contain a backslash, because ClickHouse decodes escapes
such as ``\\x6C`` in one, so its name could not be checked.

The lexer is an allowlist. Outside strings, quoted identifiers and comments
only ASCII letters, digits, ``_``, ASCII whitespace and a fixed set of
punctuation may appear; anything else is refused by name. It reads the
comment forms it supports exactly as ClickHouse does (``--`` and ``/* */``,
which nests) and refuses the rest outright: ``//``, ``#``, ``#!`` and ``$``
heredocs. Non-ASCII characters are refused because ClickHouse reads some, such
as U+2018, as string quotes. A word ending in ``e``/``E``/``p``/``P`` followed
by a sign and another sign is refused too, because ClickHouse's number lexer
takes the first sign as an exponent sign, which could swallow the first ``-``
of a ``--``. Getting any of these wrong could hide a ``;`` inside what the
lexer took for a string or comment, and refusing is the safe direction."""

from __future__ import annotations

import re
from collections.abc import Sequence

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_LEADING = frozenset({"SELECT", "WITH"})
_FORBIDDEN = frozenset({"INTO", "SETTINGS"})
_ASCII_WHITESPACE = " \t\n\r\x0b\x0c"
# Punctuation the workspace's SQL uses. "-" and "/" are comment starters only as
# "--" and "/*"; "//" is refused below. "{" "}" ":" carry {name:Type} parameters.
_PUNCTUATION = frozenset("*+-/%=<>!|:{}[].,")
_EXPONENT_LETTERS = "eEpP"
_SIGN_PAIRS = frozenset(a + b for a in "+-" for b in "+-")


# Generated from chDB 4.5.1 with chdb-core 26.11.1 on Linux (the names come from
# chdb-core, the engine; chdb itself is a wrapper that only floors it)
# (``SELECT name FROM system.table_functions``;
# ``system.functions`` names ``LIKE 'dict%'`` or ``'naiveBayesClassifier%'``;
# and ``system.functions`` in category ``AI`` plus the aliases that point into
# it). Generate them on Linux: its build has table functions the macOS build
# lacks (hdfs, deltaLake and their variants). A table function missing here is
# still refused in a table position by refuse_table_function_calls, which
# QueryService runs for every query (panels' included); guard_sql alone, the
# first layer, admits it, and the scalar positions (file, format) rely on these
# names. A test fails when the
# pinned chDB has a function these do not refuse, and on Linux when they differ
# at all. Frozen here so guard_sql stays a pure function that needs no session.
#
# To regenerate after a chDB bump: on Linux, with the new chdb and the chdb-core
# uv.lock resolves for it both installed at those exact versions (a bare
# ``pip install chdb==X`` takes the newest chdb-core), run the
# queries in test_name_lists_match_the_pinned_chdb
# (tests/unit/reporting/workspace/test_guard_functions.py), which holds their
# exact text; replace TABLE_FUNCTIONS, DICTIONARY_FUNCTIONS and AI_FUNCTIONS with
# the results, and update both versions above and both pins in pyproject.toml's
# ``sql`` extra. The same test pins which table
# functions are also scalars (file, format, fuzzQuery). If that set changes, read
# what each new one does before you touch the test: a scalar that reads outside
# the workspace belongs in _BY_NAME_UPPER beside FILE.
TABLE_FUNCTIONS = frozenset(
    {
        "SQLStandardValues",
        "arrowstream",
        "azureBlobStorage",
        "azureBlobStorageCluster",
        "bigquery",
        "cluster",
        "clusterAllReplicas",
        "cosn",
        "deltaLake",
        "deltaLakeAzure",
        "deltaLakeAzureCluster",
        "deltaLakeCluster",
        "deltaLakeLocal",
        "deltaLakeS3",
        "deltaLakeS3Cluster",
        "dictionary",
        "elasticsearch",
        "eval",
        "executable",
        "file",
        "fileCluster",
        "filesystem",
        "format",
        "fuzzJSON",
        "fuzzQuery",
        "gcs",
        "generateRandom",
        "generateSeries",
        "generate_series",
        "hdfs",
        "hdfsCluster",
        "hudi",
        "hudiCluster",
        "iceberg",
        "icebergAzure",
        "icebergAzureCluster",
        "icebergCluster",
        "icebergHDFS",
        "icebergHDFSCluster",
        "icebergLocal",
        "icebergLocalCluster",
        "icebergS3",
        "icebergS3Cluster",
        "input",
        "jdbc",
        "loop",
        "merge",
        "mergeTreeAnalyzeIndexes",
        "mergeTreeAnalyzeIndexesUUID",
        "mergeTreeCodecBlockCounts",
        "mergeTreeIndex",
        "mergeTreeProjection",
        "mergeTreeTextIndex",
        "mongodb",
        "mysql",
        "null",
        "numbers",
        "numbers_mt",
        "obfuscate",
        "odbc",
        "oss",
        "paimon",
        "paimonAzure",
        "paimonAzureCluster",
        "paimonCluster",
        "paimonHDFS",
        "paimonHDFSCluster",
        "paimonLocal",
        "paimonS3",
        "paimonS3Cluster",
        "postgresql",
        "primes",
        "prometheusQuery",
        "prometheusQueryRange",
        "python",
        "redis",
        "remote",
        "remoteSecure",
        "s3",
        "s3Cluster",
        "sqlite",
        "timeSeriesData",
        "timeSeriesMetricFamilies",
        "timeSeriesMetrics",
        "timeSeriesSamples",
        "timeSeriesSelector",
        "timeSeriesTags",
        "timeSeriesTimeRanges",
        "traceView",
        "url",
        "urlCluster",
        "values",
        "view",
        "viewExplain",
        "viewIfPermitted",
        "ytsaurus",
        "zeros",
        "zeros_mt",
    }
)
"""Every table function. User SQL calls none: the workspace's own views
already expose the results tree, and the rest reach files, the network or
other processes."""
DICTIONARY_FUNCTIONS = frozenset(
    {
        "dictGet",
        "dictGetAll",
        "dictGetChildren",
        "dictGetDate",
        "dictGetDateOrDefault",
        "dictGetDateTime",
        "dictGetDateTimeOrDefault",
        "dictGetDescendants",
        "dictGetFloat32",
        "dictGetFloat32OrDefault",
        "dictGetFloat64",
        "dictGetFloat64OrDefault",
        "dictGetHierarchy",
        "dictGetIPv4",
        "dictGetIPv4OrDefault",
        "dictGetIPv6",
        "dictGetIPv6OrDefault",
        "dictGetInt16",
        "dictGetInt16OrDefault",
        "dictGetInt32",
        "dictGetInt32OrDefault",
        "dictGetInt64",
        "dictGetInt64OrDefault",
        "dictGetInt8",
        "dictGetInt8OrDefault",
        "dictGetKeys",
        "dictGetOrDefault",
        "dictGetOrNull",
        "dictGetRoot",
        "dictGetString",
        "dictGetStringOrDefault",
        "dictGetUInt16",
        "dictGetUInt16OrDefault",
        "dictGetUInt32",
        "dictGetUInt32OrDefault",
        "dictGetUInt64",
        "dictGetUInt64OrDefault",
        "dictGetUInt8",
        "dictGetUInt8OrDefault",
        "dictGetUUID",
        "dictGetUUIDOrDefault",
        "dictHas",
        "dictIsIn",
        "naiveBayesClassifier",
        "naiveBayesClassifierWithAllProbs",
        "naiveBayesClassifierWithProb",
    }
)
"""Functions that read a dictionary, whose source can be a file or a server."""
AI_FUNCTIONS = frozenset(
    {
        "AIClassify",
        "AIEmbed",
        "AIExtract",
        "AIFilter",
        "AIGenerate",
        "AIRedact",
        "AISimilarity",
        "AITranslate",
        "aiClassify",
        "aiEmbed",
        "aiExtract",
        "aiFilter",
        "aiGenerate",
        "aiRedact",
        "aiSimilarity",
        "aiTranslate",
    }
)
"""Functions that send their text to an LLM provider over the network."""


_QUOTED = "\0quoted"
_TABLE_FUNCTIONS_UPPER = frozenset(n.upper() for n in TABLE_FUNCTIONS)
_DICTIONARY_FUNCTIONS_UPPER = frozenset(n.upper() for n in DICTIONARY_FUNCTIONS)
_AI_FUNCTIONS_UPPER = frozenset(n.upper() for n in AI_FUNCTIONS)
# Server settings include the engine's paths on the host (path, tmp_path,
# user_files_path); a viewer of a shared workspace has no business reading them.
SERVER_SETTING_FUNCTIONS = frozenset({"getServerSetting"})
_SERVER_SETTING_FUNCTIONS_UPPER = frozenset(n.upper() for n in SERVER_SETTING_FUNCTIONS)

# Scalars a higher-order function could be handed by name. Of the table
# functions only file, format and fuzzQuery are scalars too, and only file reads.
_BY_NAME_UPPER = (
    _DICTIONARY_FUNCTIONS_UPPER | _AI_FUNCTIONS_UPPER | _SERVER_SETTING_FUNCTIONS_UPPER | {"FILE"}
)


class UnsafeQueryError(ValueError):
    """The SQL is not one read-only SELECT the guard can admit."""


def _table_function_refusal(name: str) -> str:
    return (
        f"table function {name!r} is not allowed: query the workspace's tables "
        "(otel.*, run.*, source.*, role.*) instead"
    )


def _refused_call(callee: str | None) -> str | None:
    """Refuse a call that could read outside the workspace's own tables.

    Names compare case-insensitively (ClickHouse's are case-sensitive, so this
    only over-refuses), and a name shared by a scalar and a table function,
    such as ``file`` or ``format``, is refused in either position."""
    if callee is None:
        return None
    if callee is _QUOTED:
        return "a quoted name cannot be called; write the function name bare"
    name = callee.upper()
    if name in _TABLE_FUNCTIONS_UPPER:
        return _table_function_refusal(callee)
    if name in _DICTIONARY_FUNCTIONS_UPPER:
        return f"dictionary function {callee!r} is not allowed"
    if name in _AI_FUNCTIONS_UPPER:
        return f"network function {callee!r} is not allowed: it sends data to an LLM provider"
    if name in _SERVER_SETTING_FUNCTIONS_UPPER:
        return f"{callee!r} is not allowed: server settings include the engine's paths on the host"
    return None


def _refused_name(name: str, previous: str | None) -> str | None:
    """Refuse a name that could be a function passed without ``(``.

    A qualified name (after ``.``) or an alias (after ``AS``) cannot be one."""
    if previous in (".", "AS") or name.upper() not in _BY_NAME_UPPER:
        return None
    return _refused_call(name)


def _quoted_identifier(text: str, start: int, end: int) -> str:
    """The name inside the quoted identifier ``text[start:end]``."""
    body = text[start + 1 : end - 1]
    if "\\" in body:
        raise UnsafeQueryError("a backslash in a quoted identifier is not allowed")
    quote = text[start]
    return body.replace(quote * 2, quote)


def _skip_quoted(text: str, start: int) -> int:
    quote = text[start]
    i = start + 1
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == quote:
            if i + 1 < len(text) and text[i + 1] == quote:
                i += 2
                continue
            return i + 1
        i += 1
    raise UnsafeQueryError(f"unterminated {quote} literal")


def _skip_line_comment(text: str, start: int) -> int:
    """ClickHouse ends a ``--`` comment at ``\\n`` only, never at ``\\r``."""
    end = text.find("\n", start)
    return len(text) if end < 0 else end + 1


def _skip_block_comment(text: str, start: int) -> int:
    """Scan as ClickHouse does: from ``start + 2``, a ``/*`` nests, a ``*/`` ends.

    Advancing one character at a time keeps overlaps such as ``/*/`` exactly as
    ClickHouse reads them, so the lexer cannot disagree about where code resumes."""
    i = start + 2
    while i < len(text):
        if text.startswith("/*", i):
            raise UnsafeQueryError("nested /* comments are not allowed")
        if text.startswith("*/", i):
            return i + 2
        i += 1
    raise UnsafeQueryError("unterminated /* comment")


def guard_sql(sql: str) -> str:
    """``sql`` stripped of trailing ``;``, if it is one admissible SELECT.

    The guard's first layer: a lexer over frozen name lists. ``QueryService``
    adds the second, the engine's own parse of every table position
    (``refuse_table_function_calls``), before any query runs; SQL admitted
    here alone has not had that check.

    Raises ``UnsafeQueryError`` naming the rule the query breaks."""
    text = sql.strip()
    while text.endswith(";"):
        text = text[:-1].rstrip()
    if not text:
        raise UnsafeQueryError("the query is empty")
    words: list[str] = []
    depth = 0
    # The name a "(" would call: the last word or quoted identifier, carried
    # across whitespace and comments (ClickHouse allows both between the two).
    callee: str | None = None
    # The token before this one ("." or an upper-cased word), for _refused_name.
    previous: str | None = None
    refused: str | None = None
    i = 0
    while i < len(text):
        c = text[i]
        if c in "'\"`":
            end = _skip_quoted(text, i)
            if c == "'":
                callee = None
            else:
                callee = _QUOTED
                refused = refused or _refused_name(_quoted_identifier(text, i, end), previous)
            previous = _QUOTED
            i = end
            continue
        if text.startswith("--", i):
            i = _skip_line_comment(text, i)
            continue
        if text.startswith("/*", i):
            i = _skip_block_comment(text, i)
            continue
        if c in _ASCII_WHITESPACE:
            i += 1
            continue
        if c == ";":
            raise UnsafeQueryError("only one statement is allowed: remove the ';'")
        elif text.startswith("//", i):
            raise UnsafeQueryError("'//' comments are not allowed; use -- comments")
        elif c in "$#":
            raise UnsafeQueryError(
                f"'{c}' outside a string or comment is not allowed; quote it or use -- comments"
            )
        elif c == "(":
            refused = refused or _refused_call(callee)
            depth += 1
            i += 1
        elif c == ")":
            depth -= 1
            if depth < 0:
                raise UnsafeQueryError("unbalanced ')'")
            i += 1
        elif match := _WORD.match(text, i):
            word = match.group()
            if word[-1] in _EXPONENT_LETTERS and text[match.end() : match.end() + 2] in _SIGN_PAIRS:
                raise UnsafeQueryError(
                    f"a sign pair after '{word[-1]}' is ambiguous (exponent sign or comment)"
                )
            if word.upper() == "APPLY":
                raise UnsafeQueryError(
                    "APPLY is not allowed: it calls a function by name; "
                    "write the call out, e.g. length(p)"
                )
            refused = refused or _refused_name(word, previous)
            words.append(word.upper())
            callee = word
            previous = word.upper()
            i = match.end()
            continue
        elif c.isdigit() and c.isascii() or c in _PUNCTUATION:
            i += 1
        else:
            shown = repr(c) if c.isascii() and c.isprintable() else f"U+{ord(c):04X}"
            raise UnsafeQueryError(f"character {shown} outside a string or comment is not allowed")
        callee = None  # any other token ends a would-be call name
        previous = c
    if depth != 0:
        raise UnsafeQueryError("unbalanced '('")
    if not words or words[0] not in _LEADING:
        raise UnsafeQueryError("only SELECT or WITH queries are allowed")
    forbidden = sorted(_FORBIDDEN.intersection(words))
    if forbidden:
        raise UnsafeQueryError(
            f"{' and '.join(forbidden)} is not allowed: the workspace writes nothing "
            "and sets its own limits"
        )
    if refused:
        raise UnsafeQueryError(refused)
    return text


def code_tokens(sql: str, *, strings: bool = False) -> list[str]:
    """The code tokens of guarded ``sql``: words, quoted identifiers' names and
    single punctuation characters, in order, with comments left out.

    Each string literal is one token starting ``"'"``, so it still separates
    its neighbours: just ``"'"``, or with ``strings`` the quote followed by the
    literal's body (doubled quotes and backslash escapes undone). This is a
    read-only view for callers that ask which tables a query names; it admits
    nothing, so call it only on SQL ``guard_sql`` passed."""
    text = guard_sql(sql)
    tokens: list[str] = []
    i = 0
    while i < len(text):
        c = text[i]
        if c in "'\"`":
            end = _skip_quoted(text, i)
            if c != "'":
                tokens.append(_quoted_identifier(text, i, end))
            elif strings:
                body = re.sub(r"(?s)\\(.)|''", lambda m: m.group(1) or "'", text[i + 1 : end - 1])
                tokens.append("'" + body)
            else:
                tokens.append("'")
            i = end
        elif text.startswith("--", i):
            i = _skip_line_comment(text, i)
        elif text.startswith("/*", i):
            i = _skip_block_comment(text, i)
        elif c in _ASCII_WHITESPACE:
            i += 1
        elif match := _WORD.match(text, i):
            tokens.append(match.group())
            i = match.end()
        else:
            tokens.append(c)
            i += 1
    return tokens


def wrap_for_execution(sql: str, *, row_cap: int, timeout_s: int) -> str:
    """The guarded query as a subquery, capped at ``row_cap + 1`` rows."""
    return (
        f"SELECT * FROM (\n{guard_sql(sql)}\n) LIMIT {row_cap + 1} "
        f"SETTINGS max_execution_time = {timeout_s}"
    )


EXPLAIN_AST_PREFIX = "EXPLAIN AST "
"""Prefix the wrapped query with this to get the rows ``refuse_table_function_calls`` reads."""
_TABLE_SLOT_KINDS = frozenset({"TableIdentifier", "Subquery"})


def refuse_table_function_calls(ast_rows: Sequence[str]) -> None:
    """Refuse any call in a table position, whatever the function is called.

    ``ast_rows`` is chDB's ``EXPLAIN AST`` of the exact string that will run
    (``wrap_for_execution``'s), one row per node, indented one space per
    level. Each ``TableExpression`` node is a table position, and its first
    child is the table itself: admitted only as a ``TableIdentifier`` or a
    ``Subquery``. A table function (``Function <name>``) or anything else is
    refused, so a table function the frozen ``TABLE_FUNCTIONS`` list does not
    name is refused too.

    This reads the engine's own parse because a lexer cannot tell every table
    position apart: a clause keyword can be an identifier inside a FROM clause,
    and a parenthesised list that fails to parse as a subquery is read as a
    list of tables. chDB prints a node's kind before any name or alias on its
    row, and a row is one list item, so user text cannot forge or hide the
    first child."""
    for i, row in enumerate(ast_rows):
        indent = len(row) - len(row.lstrip(" "))
        if row[indent:].split(" ", 1)[0] != "TableExpression":
            continue
        child = ast_rows[i + 1] if i + 1 < len(ast_rows) else ""
        child_indent = len(child) - len(child.lstrip(" "))
        kind, _, rest = child[child_indent:].partition(" ")
        if child_indent == indent + 1 and kind in _TABLE_SLOT_KINDS:
            continue
        if child_indent == indent + 1 and kind == "Function" and rest:
            raise UnsafeQueryError(_table_function_refusal(rest.split(" ", 1)[0]))
        raise UnsafeQueryError(
            "a table expression may only name a table or be a subquery: "
            "query the workspace's tables (otel.*, run.*, source.*, role.*)"
        )
