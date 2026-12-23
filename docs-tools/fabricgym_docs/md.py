"""Small md2html Markdown builders shared by every page renderer."""

import json
import posixpath
import re
import string


def rel(from_page: str, to_page: str) -> str:
    """The relative link from one staged page to another, both root-relative paths."""
    return posixpath.relpath(to_page, posixpath.dirname(from_page) or ".")


def cell(text: str) -> str:
    """Text made safe for one pipe-table cell: newlines collapsed, pipes escaped."""
    return " ".join(text.split()).replace("|", "\\|")


def front_matter(**keys: str) -> str:
    """A flat front matter block, keys sorted, every value double-quoted."""
    lines = [
        f"{k.replace('_', '-')}: {json.dumps(v, ensure_ascii=False)}"
        for k, v in sorted(keys.items())
        if v
    ]
    return "---\n" + "\n".join(lines) + "\n---\n"


# CommonMark's backslash-escapable characters. md2html reads a chip's label
# as inline Markdown (its attribute block is taken as written), so a label
# meant as plain text is escaped with them: an asterisk stays an asterisk,
# and a bracket, written \], does not end the label.
_PUNCT = frozenset(string.punctuation)


def _escape(text: str) -> str:
    return "".join(f"\\{c}" if c in _PUNCT else c for c in text)


def _attr_value(text: str) -> str:
    """``text`` as a double-quoted attribute value md2html gives back exactly:
    it takes the value as written and decodes entities, so the quote, the
    ampersand and the backslash (which would escape a closing quote) are
    entities."""
    return text.replace("&", "&amp;").replace('"', "&quot;").replace("\\", "&#92;")


def chip(text: str, *classes: str, tip: str | None = None) -> str:
    """A chip: short ``text`` in a pill, with ``tip`` as its hover explanation.

    The tip is md2html's ``tip`` attribute: it shows shortly after the pointer
    lands or keyboard focus reaches the chip, and a screen reader hears it as
    the chip's description. ``text`` and ``tip`` are plain text."""
    attrs = " ".join(f".{c}" for c in ("chip", *classes))
    if tip is None:
        return f"[{text}]{{{attrs}}}"
    return f'[{_escape(text)}]{{{attrs} tip="{_attr_value(tip)}"}}'


def badges(kind: str | None, stability: str | None, since: str | None) -> str:
    out = []
    if kind:
        out.append(chip(kind, f"kind-{kind.replace(' ', '-')}"))
    if stability:
        out.append(chip(stability, f"stability-{stability}"))
    if since:
        out.append(chip(f"since {since}", "since"))
    return " ".join(out)


_WORD_BREAK = re.compile(r"(?<=_)(?=[^_])|(?<=[a-z0-9])(?=[A-Z])")


def breakable(name: str) -> str:
    """``name`` with a zero-width space where a reader would split it, after
    each underscore and between camel-case words, so a narrow column wraps
    ``calculate_confidence_interval`` between words, not inside one."""
    return _WORD_BREAK.sub("\u200b", name)
