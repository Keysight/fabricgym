"""Docstrings as the site reads them: a summary, a body, sections, a version.

The summary is the first paragraph, flattened to one line: it is what grids,
search results and the sidebar show. The body is the rest of the prose. A
member whose docstring has a body (or an example) gets its own Details
subsection on its page; one with only a summary stays a grid entry.

``Since: vX.Y.Z`` is read here, not by griffe, and removed before griffe
parses the rest: griffe does not reliably treat a one-line ``Title: value``
as a section, and the version must never reach the rendered prose.
"""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass, field

from griffe import Docstring, DocstringSectionKind

from fabricgym._utils.schema import SINCE_RE

VERSION_RE = re.compile(r"^v\d+\.\d+\.\d+$")


@dataclass(frozen=True)
class ParsedDoc:
    summary: str = ""
    body: str = ""
    params: dict[str, str] = field(default_factory=dict)
    # A parameter's description past its first paragraph, when it has one.
    param_bodies: dict[str, str] = field(default_factory=dict)
    returns: str = ""
    raises: tuple[tuple[str, str], ...] = ()
    examples: tuple[str, ...] = ()
    since: str | None = None
    since_count: int = 0

    @property
    def has_detail(self) -> bool:
        return bool(self.body or self.examples)


def _flat(text: str) -> str:
    return " ".join(text.split())


def parse_docstring(text: str | None) -> ParsedDoc:
    if not text or not text.strip():
        return ParsedDoc()
    found = SINCE_RE.findall(text)
    text = inspect.cleandoc(SINCE_RE.sub("", text))
    texts: list[str] = []
    params: dict[str, str] = {}
    param_bodies: dict[str, str] = {}
    returns: list[str] = []
    raises: list[tuple[str, str]] = []
    examples: list[str] = []
    for section in Docstring(text).parse("google"):
        kind = section.kind
        if kind is DocstringSectionKind.text:
            texts.append(section.value)
        elif kind is DocstringSectionKind.parameters:
            for p in section.value:
                head, _, rest = p.description.strip().partition("\n\n")
                params[p.name] = _flat(head)
                if rest.strip():
                    param_bodies[p.name] = rest.strip()
        elif kind is DocstringSectionKind.returns:
            returns.extend(_flat(r.description) for r in section.value)
        elif kind is DocstringSectionKind.raises:
            raises.extend((str(r.annotation or ""), _flat(r.description)) for r in section.value)
        elif kind is DocstringSectionKind.examples:
            for sub_kind, value in section.value:
                (examples if sub_kind is DocstringSectionKind.examples else texts).append(value)
        elif kind is DocstringSectionKind.admonition and section.value.annotation == "example":
            # griffe's google parser only knows the plural "Examples:" as a
            # section; the singular "Example:" arrives as an admonition.
            examples.append(section.value.description)
        elif kind is DocstringSectionKind.admonition:
            texts.append(f"> [!NOTE]\n> **{section.title}** {_flat(section.value.description)}")
    full = "\n\n".join(t.strip() for t in texts if t.strip())
    summary, _, body = full.partition("\n\n")
    return ParsedDoc(
        summary=_flat(summary),
        body=body.strip(),
        params=params,
        param_bodies=param_bodies,
        returns=" ".join(returns),
        raises=tuple(raises),
        examples=tuple(examples),
        since=found[0] if found else None,
        since_count=len(found),
    )
