"""Fail when core code names a network operating system (spec §9, anti-goals).

Core reaches every NOS through the ``fabricgym.nos`` registry, so no code
under ``fabricgym/`` outside the NOS packages (``fabricgym/sonic/``,
``fabricgym/nxos/``) should name one. This scans every ``*.py`` file there
with ``ast`` and flags any string or bytes literal (f-string parts included) or
identifier (names, attributes, arguments, definitions, imports) matching
``PATTERN``.

Documentation is not code and is never flagged: comments (``ast`` drops
them), docstrings, bare string statements (attribute docstrings), and the
values of documentation keywords (pydantic ``Field(description=...)``,
typer/click ``help=``).

A site that must stay is listed in ``ALLOWED`` by file and enclosing scope,
with its reason; ``"*"`` allows a whole file. An entry that no longer
matches a finding fails the gate too, so the list cannot go stale.

Usage: ``python tools/nos_gate.py [--root DIR]`` (exit 1 on a finding).
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

# A NOS name delimited by anything but a letter or digit: `_`, `-` and `.`
# separate (`sonic_state`, `docker-sonic-vs`), while `SONiCDriver`, `ceos2`
# and `videos` are not NOS names.
PATTERN = re.compile(r"(?i)(?<![a-z0-9])(sonic|eos|nxos|ceos|srlinux)(?![a-z0-9])")
EXEMPT_PACKAGES = ("fabricgym/sonic/", "fabricgym/nxos/")
DOC_KEYWORDS = frozenset({"description", "help", "short_help", "epilog"})
REPO_ROOT = Path(__file__).resolve().parents[1]

# (file, scope) -> reason. The scope is the enclosing definition's dotted
# name, or a module- or class-level assignment's target; "*" is the file.
# A "phase N" reason names the plan phase that removes the entry.
ALLOWED: dict[tuple[str, str], str] = {
    # Core-registered gNMI profiles for kinds no NOS definition serves yet
    # (spec §7): collection from them works today through core's generic
    # builder, and removing them would drop it. They move into their NOS
    # plugins when those exist.
    ("fabricgym/_infrastructure/telemetry/gnmi_profile.py", "CORE_PROFILES"): (
        "core-registered gNMI profiles for kinds with no NOS definition"
    ),
    # Containerlab's own kind names (`nokia_srlinux`, `arista_ceos` and their
    # deprecated aliases), parsed from a clab topology: not FabricGym NOS kinds.
    ("fabricgym/_infrastructure/clab_import/parser.py", "KIND_ALIASES"): (
        "containerlab kind-name parsing"
    ),
    # Example YAML in the missing-`role_defaults:` error, showing the shipped
    # default NOS; a test pins the shape (`spine: {nos: sonic`).
    ("fabricgym/_domain/fabric/platform.py", "_ROLE_DEFAULTS_EXAMPLE"): (
        "example YAML in an error message, naming the shipped default"
    ),
    # Commented YAML written into a new fabric file, documenting the shipped
    # default NOS on containerlab and showing a per-role `nos:` override.
    ("fabricgym/_infrastructure/fabric/deployers.py", "_CONTAINERLAB_HINT"): (
        "scaffold comments naming the shipped default"
    ),
    ("fabricgym/_infrastructure/fabric/deployers.py", "_PHYSICAL_HINT"): (
        "scaffold comments naming the shipped default"
    ),
}


@dataclass(frozen=True)
class Finding:
    """One flagged literal or identifier."""

    path: str
    line: int
    scope: str
    text: str

    def __str__(self) -> str:
        shown = self.text if len(self.text) <= 70 else self.text[:67] + "..."
        return f"{self.path}:{self.line}: {shown!r} (in {self.scope})"


def _documentation_ids(tree: ast.AST) -> set[int]:
    """ids of the string nodes that are documentation, not code."""
    ids: set[int] = set()
    for node in ast.walk(tree):
        # Docstrings and attribute docstrings: a string statement on its own.
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            ids.add(id(node.value))
        elif isinstance(node, ast.keyword) and node.arg in DOC_KEYWORDS:
            ids.update(id(sub) for sub in ast.walk(node.value))
    return ids


def _names(node: ast.AST) -> Iterator[str]:
    """The identifiers and string values a node carries itself."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    elif isinstance(node, ast.Constant) and isinstance(node.value, bytes):
        yield node.value.decode("latin-1")
    elif isinstance(node, ast.Name):
        yield node.id
    elif isinstance(node, ast.Attribute):
        yield node.attr
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        yield node.name
    elif isinstance(node, ast.arg):
        yield node.arg
    elif isinstance(node, ast.keyword) and node.arg:
        yield node.arg
    elif isinstance(node, ast.alias):
        yield node.name
        if node.asname:
            yield node.asname
    elif isinstance(node, ast.ImportFrom) and node.module:
        yield node.module


def _target_name(stmt: ast.stmt) -> str | None:
    targets: list[ast.expr] = []
    if isinstance(stmt, ast.Assign):
        targets = stmt.targets
    elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
        targets = [stmt.target]
    for target in targets:
        if isinstance(target, ast.Name):
            return target.id
    return None


def scan_source(source: str, path: str) -> list[Finding]:
    """Every NOS-naming literal or identifier in one file's code."""
    tree = ast.parse(source, filename=path)
    docs = _documentation_ids(tree)
    findings: list[Finding] = []

    def visit(node: ast.AST, scope: str, *, in_def: bool) -> None:
        if id(node) not in docs:
            for text in _names(node):
                if PATTERN.search(text):
                    line = getattr(node, "lineno", 0)
                    findings.append(Finding(path, line, scope or "<module>", text))
        for child in ast.iter_child_nodes(node):
            child_scope, child_in_def = scope, in_def
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                child_scope = f"{scope}.{child.name}" if scope else child.name
                child_in_def = not isinstance(child, ast.ClassDef)
            elif not in_def and isinstance(child, ast.stmt):
                # A module- or class-level assignment is its own scope.
                name = _target_name(child)
                if name is not None:
                    child_scope = f"{scope}.{name}" if scope else name
            visit(child, child_scope, in_def=child_in_def)

    visit(tree, "", in_def=False)
    return sorted(findings, key=lambda f: (f.line, f.scope, f.text))


def scan(root: Path) -> list[Finding]:
    """Findings in every core file under ``root/fabricgym``."""
    findings: list[Finding] = []
    for file in sorted((root / "fabricgym").rglob("*.py")):
        rel = file.relative_to(root).as_posix()
        if rel.startswith(EXEMPT_PACKAGES) or "__pycache__" in rel:
            continue
        findings.extend(scan_source(file.read_text(encoding="utf-8"), rel))
    return findings


def apply_allow_list(
    findings: list[Finding], allowed: dict[tuple[str, str], str]
) -> tuple[list[Finding], list[tuple[str, str]]]:
    """``(findings not allowed, allow-list entries that matched nothing)``."""
    used: set[tuple[str, str]] = set()
    flagged: list[Finding] = []
    for finding in findings:
        for key in ((finding.path, finding.scope), (finding.path, "*")):
            if key in allowed:
                used.add(key)
                break
        else:
            flagged.append(finding)
    return flagged, [key for key in allowed if key not in used]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root")
    root: Path = parser.parse_args(argv).root.resolve()
    flagged, stale = apply_allow_list(scan(root), ALLOWED)
    # The allow-list names this repository's files; a scan of another tree
    # (the gate's own tests) cannot judge it stale.
    if root != REPO_ROOT:
        stale = []
    for finding in flagged:
        print(finding)
    for path, scope in stale:
        print(f"{path}: allow-list entry for {scope!r} matches nothing; remove it")
    if flagged or stale:
        print(
            f"\nnos-gate: {len(flagged)} NOS name(s) in core code, {len(stale)} stale "
            "allow-list entr(ies). Reach the NOS through its registry definition, or "
            "allow-list the site in tools/nos_gate.py with its reason."
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
