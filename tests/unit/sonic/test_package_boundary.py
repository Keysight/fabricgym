"""``fabricgym.sonic`` and ``fabricgym.nxos`` are built like outside NOS plugins (spec §3).

Each imports only core's public modules, and nothing outside it imports it: the
registry reaches it through its ``fabricgym.nos`` entry point.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

import fabricgym

_PACKAGE_ROOT = Path(fabricgym.__file__).parent

# The in-wheel NOS packages, each held to the same boundary.
_NOS_PACKAGES = ("sonic", "nxos")


def _package_string(name: str) -> re.Pattern[str]:
    """A string naming a NOS package as a module path or a file path."""
    return re.compile(rf"\bfabricgym[./]{name}\b")


_DYNAMIC_IMPORTERS = frozenset({"import_module", "__import__"})


def _package_parts(path: Path, root: Path) -> list[str]:
    parts = list(path.relative_to(root.parent).with_suffix("").parts)
    # ``pkg/__init__.py`` is package ``pkg``; ``pkg/mod.py`` lives in ``pkg``.
    return parts[:-1]


def _resolve_from(node: ast.ImportFrom, path: Path, root: Path) -> str:
    if node.level == 0:
        return node.module or ""
    base = _package_parts(path, root)
    if node.level > 1:
        base = base[: len(base) - (node.level - 1)]
    return ".".join([*base, *([node.module] if node.module else [])])


def _docstring_ids(tree: ast.Module) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                ids.add(id(body[0].value))
    return ids


def _imported_modules(path: Path, root: Path = _PACKAGE_ROOT) -> list[str]:
    """Every module a file imports, statically or by a string passed to an importer.

    Relative imports are resolved against the file's own package, and
    ``from X import y`` yields both ``X`` and ``X.y`` (``y`` may be a module).
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = _resolve_from(node, path, root)
            names.append(module)
            names.extend(f"{module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Call) and node.args:
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            target = node.args[0]
            if (
                called in _DYNAMIC_IMPORTERS
                and isinstance(target, ast.Constant)
                and isinstance(target.value, str)
            ):
                names.append(target.value)
    return names


def _sonic_strings(path: Path, name: str = "sonic") -> list[str]:
    """Non-docstring string literals (f-string parts included) naming ``fabricgym.sonic``."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    docstrings = _docstring_ids(tree)
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        and _package_string(name).search(node.value)
    ]


def _is_fabricgym(module: str) -> bool:
    return module == "fabricgym" or module.startswith("fabricgym.")


def _is_sonic(module: str, name: str = "sonic") -> bool:
    return module == f"fabricgym.{name}" or module.startswith(f"fabricgym.{name}.")


def _private_core_imports(sonic: Path, root: Path) -> list[str]:
    return [
        f"{path.relative_to(root)}: {module}"
        for path in sorted(sonic.rglob("*.py"))
        for module in _imported_modules(path, root)
        if _is_fabricgym(module)
        and not _is_sonic(module, sonic.name)
        and any(seg.startswith("_") for seg in module.split("."))
    ]


def _core_references_to_sonic(sonic: Path, root: Path) -> list[str]:
    found: list[str] = []
    name = sonic.name
    for path in sorted(root.rglob("*.py")):
        if sonic in path.parents:
            continue
        rel = path.relative_to(root)
        found.extend(f"{rel}: {m}" for m in _imported_modules(path, root) if _is_sonic(m, name))
        found.extend(f"{rel}: string {s!r}" for s in _sonic_strings(path, name))
    return found


@pytest.mark.parametrize("name", _NOS_PACKAGES)
def test_package_exists(name: str) -> None:
    assert (_PACKAGE_ROOT / name / "__init__.py").is_file()


@pytest.mark.parametrize("name", _NOS_PACKAGES)
def test_nos_package_imports_only_public_core_modules(name: str) -> None:
    assert _private_core_imports(_PACKAGE_ROOT / name, _PACKAGE_ROOT) == []


@pytest.mark.parametrize("name", _NOS_PACKAGES)
def test_nothing_outside_the_nos_package_imports_it(name: str) -> None:
    assert _core_references_to_sonic(_PACKAGE_ROOT / name, _PACKAGE_ROOT) == []


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_scanner_flags_every_forbidden_form(tmp_path: Path) -> None:
    """Self-test: each import form the gate forbids is flagged, in both directions."""
    root = tmp_path / "fabricgym"
    sonic = root / "sonic"
    _write(root / "__init__.py", '"""Mentions fabricgym.sonic in a docstring only."""\n')
    _write(sonic / "__init__.py", "")
    _write(
        sonic / "driver.py",
        "import importlib\n"
        "from fabricgym._infrastructure.fabric import managed_ssh\n"
        "from fabricgym import _api_meta\n"
        "from .._infrastructure.fabric import managed_ssh as m2\n"
        "from .. import _lazy\n"
        "from ..fabric import _x\n"
        "from . import state\n"
        "from .state import _private_helper\n"
        "importlib.import_module('fabricgym._dyn_a')\n"
        "__import__('fabricgym._dyn_b')\n",
    )
    _write(
        root / "core_static.py",
        "import fabricgym.sonic.driver\nfrom fabricgym.sonic import NOS_DEFINITION\n",
    )
    _write(root / "core_relative.py", "from .sonic import driver\nfrom . import sonic\n")
    _write(root / "pkg" / "deep.py", "from ..sonic import NOS_DEFINITION\n")
    _write(
        root / "core_strings.py",
        '"""Docstring naming fabricgym.sonic is fine."""\n'
        "import importlib\n"
        "importlib.import_module('fabricgym.sonic.driver')\n"
        "_EXPORTS = {'NOS': 'fabricgym.sonic'}\n"
        "PATH = 'src/fabricgym/sonic/qos.py'\n"
        "x = 1\n"
        "MSG = f'see fabricgym.sonic.{x}'\n",
    )

    private = _private_core_imports(sonic, root)
    for expected in (
        "fabricgym._infrastructure.fabric",
        "fabricgym._api_meta",
        "fabricgym._lazy",
        "fabricgym.fabric._x",
        "fabricgym._dyn_a",
        "fabricgym._dyn_b",
    ):
        assert any(line.endswith(f": {expected}") for line in private), (expected, private)
    # Intra-package imports, private helpers included, are allowed.
    assert not any("state" in line for line in private), private

    core = _core_references_to_sonic(sonic, root)
    for expected in (
        "core_static.py: fabricgym.sonic.driver",
        "core_static.py: fabricgym.sonic",
        "core_relative.py: fabricgym.sonic.driver",
        "core_relative.py: fabricgym.sonic",
        "pkg/deep.py: fabricgym.sonic",
        "core_strings.py: fabricgym.sonic.driver",
        "core_strings.py: string 'fabricgym.sonic'",
        "core_strings.py: string 'src/fabricgym/sonic/qos.py'",
        "core_strings.py: string 'see fabricgym.sonic.'",
    ):
        assert expected in core, (expected, core)
    # Docstrings are not references.
    assert not any(line.startswith("__init__.py") for line in core), core
    assert not any("Docstring" in line for line in core), core


def test_scanner_applies_to_the_nxos_package_too(tmp_path: Path) -> None:
    root = tmp_path / "fabricgym"
    nxos = root / "nxos"
    _write(root / "__init__.py", "")
    _write(nxos / "__init__.py", "from fabricgym._infrastructure.fabric import nos_registry\n")
    _write(root / "core.py", "from fabricgym.nxos import NOS_DEFINITION\nP = 'fabricgym.nxos'\n")
    assert _private_core_imports(nxos, root) != []
    core = _core_references_to_sonic(nxos, root)
    assert "core.py: fabricgym.nxos" in core
    assert "core.py: string 'fabricgym.nxos'" in core
