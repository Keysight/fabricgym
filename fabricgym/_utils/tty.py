"""Terminal detection shared by the CLI, config and infrastructure layers."""

from __future__ import annotations

import sys


def stdin_is_terminal() -> bool:
    """True only when stdin is an open terminal.

    A closed, missing or piped stdin (how a calling tool runs child processes) is
    "no terminal": callers must not wait for an answer there.
    """
    stdin = sys.stdin
    if stdin is None:
        return False
    try:
        return stdin.isatty()
    except (ValueError, OSError, AttributeError):
        return False
