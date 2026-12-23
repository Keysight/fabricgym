"""CLI output under test is plain text, whatever host runs the tests.

Typer and Rich style help and errors for a terminal (ANSI codes that split
``--yes`` into pieces) when ``GITHUB_ACTIONS``, ``FORCE_COLOR`` or
``PY_COLORS`` is set, and decide once, at import. CLI tests assert on plain
text, so ``tests/conftest.py`` imports this first, before anything imports
either; removing the variables from the environment also covers the CLIs the
tests start as subprocesses.
"""

import os

for _name in ("GITHUB_ACTIONS", "FORCE_COLOR", "PY_COLORS"):
    os.environ.pop(_name, None)
