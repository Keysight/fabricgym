"""The executed examples (docs/site/contributing/docs.md#code).

Every ``python`` fence in a hand-written site page runs, top to bottom, the
fences of one page sharing one namespace the way a reader's session would.
Every docstring ``Example:`` the reference pages show runs too, each in a
namespace of its own. A fence marked ``{.illustrative}`` (it needs a lab, a
container runtime or a vendor wheel) is shown and compiled, and only its
top-level ``fabricgym`` imports run.
"""

from __future__ import annotations

import ast
import re
import traceback
from dataclasses import dataclass
from pathlib import Path

from .collect_api import Api

SITE = Path(__file__).resolve().parents[2] / "docs" / "site"

_OPEN = re.compile(r"^(?P<fence>`{3,}|~{3,})\s*(?P<info>.*)$")


@dataclass(frozen=True)
class Fence:
    line: int
    code: str
    runnable: bool


def fences(text: str) -> list[Fence]:
    """Each python fence, with the line of its first code line."""
    out: list[Fence] = []
    lines = text.splitlines(keepends=True)
    i = 0
    while i < len(lines):
        m = _OPEN.match(lines[i].rstrip("\n"))
        if not m:
            i += 1
            continue
        fence, info = m["fence"], m["info"]
        start = i + 1
        j = start
        while j < len(lines):
            close = lines[j].strip()
            if close.startswith(fence[0]) and set(close) == {fence[0]} and len(close) >= len(fence):
                break
            j += 1
        words = info.split()
        if words and words[0] == "python":
            out.append(Fence(start + 1, "".join(lines[start:j]), ".illustrative" not in info))
        i = j + 1
    return out


def python_fences(text: str) -> list[tuple[int, str]]:
    """Each runnable python fence as (line of its first code line, code)."""
    return [(f.line, f.code) for f in fences(text) if f.runnable]


def is_fenced(example: str) -> bool:
    """Whether a docstring example fences its code itself (the reference
    pages show it as written) rather than being bare python (they fence it)."""
    return any(_OPEN.match(line.strip()) for line in example.splitlines())


def _fabricgym_imports(tree: ast.Module) -> ast.Module:
    """The top-level statements importing from ``fabricgym``: what an
    illustrative fence can still check, so a renamed export fails it."""

    def ours(name: str | None) -> bool:
        return name is not None and (name == "fabricgym" or name.startswith("fabricgym."))

    body = [
        node
        for node in tree.body
        if (isinstance(node, ast.ImportFrom) and node.level == 0 and ours(node.module))
        or (isinstance(node, ast.Import) and all(ours(a.name) for a in node.names))
    ]
    return ast.Module(body=body, type_ignores=[])


def _run(fence: Fence, filename: str, namespace: dict[str, object], where: str) -> None:
    # Padding keeps the source's own line numbers in a traceback.
    try:
        tree = ast.parse("\n" * (fence.line - 1) + fence.code, filename)
        exec(
            compile(tree if fence.runnable else _fabricgym_imports(tree), filename, "exec"),
            namespace,
        )
    except BaseException as exc:
        frames = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename == filename]
        line = getattr(exc, "lineno", None) if isinstance(exc, SyntaxError) else None
        at = line or (frames[-1].lineno if frames else fence.line)
        raise AssertionError(
            f"{where}:{at}: the example fails ({type(exc).__name__}: {exc}); "
            f"mark the fence {{.illustrative}} only if it cannot run here"
        ) from exc


def run_page(page: Path) -> None:
    """Run a page's fences in one namespace; a failure names page:line."""
    namespace: dict[str, object] = {"__name__": "__docs_example__"}
    for fence in fences(page.read_text()):
        _run(fence, str(page), namespace, page.name)


def docstring_examples(api: Api) -> list[tuple[str, str]]:
    """Every example a reference page shows, as (qualified name, example)."""
    out: list[tuple[str, str]] = []
    for o in api.objects:
        out += [(o.qualname, ex) for ex in o.doc.examples]
        for m in [*o.fields, *o.params, *o.methods]:
            out += [(f"{o.qualname}.{m.name}", ex) for ex in m.doc.examples]
    return out


def run_example(where: str, example: str) -> None:
    """Run one docstring example in a namespace of its own; a failure names
    the object and the example's line."""
    found = fences(example) if is_fenced(example) else [Fence(1, example, True)]
    namespace: dict[str, object] = {"__name__": "__docs_example__"}
    for fence in found:
        _run(fence, f"<example {where}>", namespace, where)
