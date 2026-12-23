"""The CLI is built on typer's public API only, so a typer upgrade cannot break it quietly.

typer 0.26 vendored click as ``typer._click`` and stopped supporting apps that
reach the click objects underneath (typer's docs, "Vendored Click"). Every
module here therefore uses only the names typer exports at its top level, plus
``typer.testing``. The one exception is shell completion, which has no public
API: its private imports live in ``fabricgym/_cli/_completion.py`` alone, and
``test_shell_completion.py`` checks what they produce.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
ROOTS = [REPO / "fabricgym", REPO / "docs-tools" / "fabricgym_docs", REPO / "tests"]
COMPLETION_MODULE = REPO / "fabricgym" / "_cli" / "_completion.py"

# The top-level names typer exports on every version the CLI supports (0.24 to
# 0.27); 0.27 dropped clear, echo_via_pager, edit, open_file, pause and unstyle.
PUBLIC = {
    "Abort", "Argument", "BadParameter", "CallbackParam", "Context", "Exit",
    "FileBinaryRead", "FileBinaryWrite", "FileText", "FileTextWrite", "Option",
    "Typer", "confirm", "echo", "format_filename", "get_app_dir",
    "get_binary_stream", "get_terminal_size", "get_text_stream", "getchar",
    "launch", "progressbar", "prompt", "run", "secho", "style",
    # Public modules.
    "colors", "testing",
}  # fmt: skip
PUBLIC_MODULES = {"typer", "typer.colors", "typer.testing"}


def _violations(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top == "click" or (top == "typer" and alias.name not in PUBLIC_MODULES):
                    found.append(f"{path.name}:{node.lineno} import {alias.name}")
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            top = node.module.split(".")[0]
            if top == "click":
                found.append(f"{path.name}:{node.lineno} from {node.module}")
            elif node.module == "typer":
                found += [
                    f"{path.name}:{node.lineno} from typer import {a.name}"
                    for a in node.names
                    if a.name not in PUBLIC
                ]
            elif top == "typer" and node.module not in PUBLIC_MODULES:
                found.append(f"{path.name}:{node.lineno} from {node.module}")
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "typer"
            and node.attr not in PUBLIC
        ):
            found.append(f"{path.name}:{node.lineno} typer.{node.attr}")
    return found


def _sources() -> list[Path]:
    this = Path(__file__).resolve()
    return [
        p
        for root in ROOTS
        for p in sorted(root.rglob("*.py"))
        if p.resolve() not in (this, COMPLETION_MODULE)
    ]


def test_nothing_imports_click_or_typer_internals() -> None:
    found = [v for p in _sources() for v in _violations(p)]
    assert found == [], "\n".join(found)


def test_the_guard_sees_each_kind_of_violation(tmp_path: Path) -> None:
    # A guard that matched nothing would pass on any tree.
    bad = tmp_path / "bad.py"
    bad.write_text(
        "import click\n"
        "import typer.main\n"
        "from click.exceptions import UsageError\n"
        "from typer.core import TyperGroup\n"
        "from typer import _click\n"
        "import typer\n"
        "typer.main.get_command\n"
        "typer.Option\n"
        "from typer.testing import CliRunner\n"
    )
    assert [v.split(" ", 1)[1] for v in _violations(bad)] == [
        "import click",
        "import typer.main",
        "from click.exceptions",
        "from typer.core",
        "from typer import _click",
        "typer.main",
    ]


def test_only_the_completion_module_imports_typers_completion_internals() -> None:
    text = COMPLETION_MODULE.read_text()
    assert "typer._completion_shared" in text
    assert "typer._completion_classes" in text
