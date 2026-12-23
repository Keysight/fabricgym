"""Helpers for JSON schemas generated from Pydantic models."""

from __future__ import annotations

import re
from typing import Any

# A docstring's version line, wherever it sits: the documentation site reads
# the version from it (group 1), and every schema consumer strips it.
SINCE_RE = re.compile(r"^[ \t]*Since:[ \t]*(\S+)[ \t]*$", re.MULTILINE)
_BLANK_RUN = re.compile(r"\n[ \t]*\n(?:[ \t]*\n)+")


def _drop_since(text: str) -> str:
    if not SINCE_RE.search(text):
        return text
    return _BLANK_RUN.sub("\n\n", SINCE_RE.sub("", text)).strip()


def strip_since(node: Any) -> Any:
    """Drop every `Since: vX.Y.Z` line from every `description` in a schema.

    Pydantic copies a model's docstring into its schema; the version line is
    documentation-site metadata, not something an editor tooltip, a config
    page or a CLI consumer should see.
    """
    if isinstance(node, dict):
        return {
            k: _drop_since(v) if k == "description" and isinstance(v, str) else strip_since(v)
            for k, v in node.items()
        }
    if isinstance(node, list):
        return [strip_since(v) for v in node]
    return node
