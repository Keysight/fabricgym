"""Retarget a real-world dashboard query corpus to the synthetic fixture.

Input: the source corpus.jsonl and, beside it, rename-map.json (both outside
the repo). Output: corpus.jsonl here. The source's identifiers (metric, span
and attribute names, column aliases) map to the fixture's neutral names via
rename-map.json, a JSON object of source identifier to neutral identifier; it
lives with the source because its keys are the source's vocabulary. The
test-case literals (string literals compared to a resource attribute) map to
the fixture's case names; the two 13-digit ms window bounds map to the
fixture window; trailing FORMAT clauses are stripped (the test appends its
own); query 19 gets a tie-breaker it needs for a deterministic LIMIT.

    uv run --no-sync python tests/integration/otel/make_corpus.py <source>/corpus.jsonl
"""

import json
import re
import sys
from pathlib import Path

T0_MS = 1_791_249_944_000
LO, HI = T0_MS - 60_000, T0_MS + 3_600_000
OUT = Path(__file__).with_name("corpus.jsonl")
CASE_NAMES = ["case_a", "case_b", "case_c"]
# A dotted identifier; an optional single-letter table alias (`m.`, `l.`) is
# kept and the rest looked up, so `m.<alias>` renames with `<alias>`.
TOKEN = re.compile(r"(?<![\w.])([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)(?![\w])")
CASE_LITERAL = re.compile(r"ResourceAttributes\['[^']+'\]\) = '([^']*)'")


def _rename(q: str, names: dict[str, str]) -> str:
    def sub(m: re.Match[str]) -> str:
        token = m.group(1)
        if token in names:
            return names[token]
        table, dot, rest = token.partition(".")
        if dot and len(table) == 1 and rest in names:
            return f"{table}.{names[rest]}"
        return token

    return TOKEN.sub(sub, q)


def main(src: str) -> None:
    source = Path(src)
    names: dict[str, str] = json.loads(source.with_name("rename-map.json").read_text())
    lines = source.read_text().splitlines()
    cases: dict[str, str] = {}
    out = []
    for i, line in enumerate(lines):
        q = json.loads(line)["q"].strip()
        for lit in CASE_LITERAL.findall(q):
            cases.setdefault(lit, CASE_NAMES[len(cases) % 3])
        for lit, name in cases.items():
            q = q.replace(f"'{lit}'", f"'{name}'")
        stamps = sorted(set(re.findall(r"_CAST\((\d{13}), 'Int64'\)", q)))
        if len(stamps) not in (0, 2):
            raise SystemExit(f"query {i}: expected 0 or 2 window literals, got {len(stamps)}")
        if stamps:
            for old, new in zip(stamps, (LO, HI), strict=True):
                q = q.replace(f"_CAST({old}, 'Int64')", f"_CAST({new}, 'Int64')")
        q = re.sub(r"\bFORMAT\s+\w+\s*$", "", q).strip()
        q = _rename(q, names)
        if i == 19:
            worker = names.get("rank", "rank")
            q = q.replace("ORDER BY time_ms ASC", f"ORDER BY time_ms ASC, {worker} ASC")
        if re.search(r"/home/|/Users/|@", q):
            raise SystemExit(f"query {i}: looks like it carries a path or user; review by hand")
        out.append(json.dumps({"q": q}))
    OUT.write_text("\n".join(out) + "\n")
    print(f"wrote {len(out)} queries; {len(cases)} test cases")


if __name__ == "__main__":
    main(sys.argv[1])
