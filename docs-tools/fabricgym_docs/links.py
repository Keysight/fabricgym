"""Every public name's page, and the links that point at them.

Type annotations are linked from griffe's canonical paths, so a link is
never a guess. Prose links are explicit Markdown reference links, resolved
here; an unresolved or ambiguous one is an error, never a plain word.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from griffe import ExprName

from .collect_api import Api
from .md import rel


class LinkError(Exception):
    pass


def code(text: str) -> str:
    fence = "``" if "`" in text else "`"
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


# The anchors an object page's own headings take (render_reference).
SECTION_ANCHORS = frozenset(
    {
        "fields",
        "field-details",
        "parameters",
        "parameter-details",
        "returns",
        "raises",
        "methods",
        "method-details",
        "example",
        "published-through",
    }
)


def detail_anchor(member_name: str, prefix: str = "") -> str:
    """A detailed member's anchor: its name, or member-<name> when the bare
    name is a section heading's anchor on the same page."""
    slug = prefix + member_name.lower()
    return f"member-{slug}" if slug in SECTION_ANCHORS else slug


def member_anchor(member_name: str, detailed: bool, section: str) -> str:
    return detail_anchor(member_name) if detailed else section


class Inventory:
    def __init__(self) -> None:
        # Set for a plugin-only build: core's pages are not staged, so links
        # into them go to core's published site instead.
        self.external_base: str | None = None
        self.targets: dict[str, tuple[str, str]] = {}
        self.by_defining: dict[str, str] = {}
        self.short: dict[str, list[str]] = defaultdict(list)

    def add(self, qualname: str, page: str, anchor: str = "", defining: str | None = None) -> None:
        self.targets[qualname] = (page, anchor)
        self.short[qualname.rsplit(".", 1)[1]].append(qualname)
        # An annotation written against the public subject (reporting.Slot)
        # has the public path as its canonical path.
        self.by_defining.setdefault(qualname, qualname)
        if defining:
            self.by_defining.setdefault(defining, qualname)

    def resolve(self, ref: str, namespace: str | None) -> str:
        ref = ref.strip().strip("`")
        for candidate in (ref, f"fabricgym.{ref}"):
            if candidate in self.targets:
                return candidate
        if namespace and f"{namespace}.{ref}" in self.targets:
            return f"{namespace}.{ref}"
        found = self.short.get(ref, [])
        pages = {self.targets[q] for q in found}
        if not found:
            raise LinkError(f"no public name {ref!r}")
        if len(pages) > 1:
            names = ", ".join(sorted(q.removeprefix("fabricgym.") for q in found))
            raise LinkError(f"{ref!r} is ambiguous ({names}); write the qualified name")
        return sorted(found)[0]

    def href(self, from_page: str, qualname: str) -> str:
        page, anchor = self.targets[qualname]
        if self.external_base is not None:
            return (
                self.external_base
                + page.removesuffix(".md")
                + ".html"
                + (f"#{anchor}" if anchor else "")
            )
        return rel(from_page, page) + (f"#{anchor}" if anchor else "")

    def to_json(self, version: str) -> dict:
        objects = {}
        for q in sorted(self.targets):
            page, anchor = self.targets[q]
            objects[q] = page.removesuffix(".md") + ".html" + (f"#{anchor}" if anchor else "")
        return {"version": version, "objects": objects}


def build_inventory(api: Api) -> Inventory:
    inv = Inventory()
    for ns in api.namespaces:
        inv.targets[ns.name] = (ns.page, "")
    for o in api.objects:
        for q in (o.qualname, *o.aliases):
            inv.add(q, o.page, defining=o.defining if q == o.qualname else None)
            for section, members in (("fields", o.fields), ("methods", o.methods)):
                for m in members:
                    inv.targets[f"{q}.{m.name}"] = (
                        o.page,
                        member_anchor(m.name, m.doc.has_detail, section),
                    )
    return inv


_REF = re.compile(r"\[([^\[\]\n]+)\]\[([^\[\]\n]*)\]")
_FENCE = re.compile(r"^(```|~~~)")
_TICKS = re.compile(r"`+")
_DEFINITION = re.compile(r"^ {0,3}\[([^\[\]\n]+)\]:[ \t]*\S", re.MULTILINE)


def _label_key(label: str) -> str:
    """A link label as CommonMark matches it: case-folded, inner whitespace collapsed."""
    return " ".join(label.split()).casefold()


def _code_spans(text: str) -> list[tuple[int, int]]:
    """CommonMark code spans: a run of N backticks closes at the next run of exactly N."""
    runs = [(m.start(), m.end()) for m in _TICKS.finditer(text)]
    spans: list[tuple[int, int]] = []
    i = 0
    while i < len(runs):
        n = runs[i][1] - runs[i][0]
        close = next((j for j in range(i + 1, len(runs)) if runs[j][1] - runs[j][0] == n), None)
        if close is None:
            i += 1
            continue
        spans.append((runs[i][0], runs[close][1]))
        i = close + 1
    return spans


def _rewrite_prose(
    text: str,
    from_page: str,
    namespace: str | None,
    inv: Inventory,
    errors: list[str],
    defined: set[str],
) -> str:
    spans = _code_spans(text)

    def sub(m: re.Match[str]) -> str:
        if any(a <= m.start() < b for a, b in spans):
            return m.group(0)
        label, ref = m.group(1), m.group(2) or m.group(1)
        # An ordinary Markdown reference link: its target is defined in the text.
        if _label_key(ref) in defined:
            return m.group(0)
        try:
            return f"[{label}]({inv.href(from_page, inv.resolve(ref, namespace))})"
        except LinkError as exc:
            errors.append(f"{from_page}: {exc}")
            return m.group(0)

    return _REF.sub(sub, text)


def rewrite_links(
    text: str, from_page: str, namespace: str | None, inv: Inventory
) -> tuple[str, list[str]]:
    errors: list[str] = []
    out: list[str] = []
    prose: list[str] = []
    in_fence = False
    defined = {_label_key(m.group(1)) for m in _DEFINITION.finditer(text)}

    def flush() -> None:
        # Code spans do not cross a blank line, so each paragraph is scanned alone.
        chunk = "".join(prose)
        prose.clear()
        for part in re.split(r"(\n[ \t]*\n)", chunk):
            out.append(_rewrite_prose(part, from_page, namespace, inv, errors, defined))

    for line in text.splitlines(keepends=True):
        if _FENCE.match(line.lstrip()):
            if not in_fence:
                flush()
            in_fence = not in_fence
            out.append(line)
        elif in_fence:
            out.append(line)
        else:
            prose.append(line)
    flush()
    return "".join(out), errors


def render_annotation(annotation: Any, from_page: str, inv: Inventory) -> str:
    if annotation is None:
        return ""
    tokens = [annotation] if isinstance(annotation, str) else list(annotation.iterate(flat=True))
    out: list[str] = []
    plain = ""
    for t in tokens:
        q = inv.by_defining.get(t.canonical_path) if isinstance(t, ExprName) else None
        if q is None:
            plain += str(t)
            continue
        if plain:
            out.append(code(plain))
            plain = ""
        out.append(f"[{code(str(t))}]({inv.href(from_page, q)})")
    if plain:
        out.append(code(plain))
    return "".join(out)
