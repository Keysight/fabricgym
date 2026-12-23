"""The shell profile block (docs/site/contributing/design/installation.md#d16).

Pure file logic: no prompting and no printing. ``plan_profile_edit`` decides what
should happen and ``apply_profile_edit`` does it; the CLI shows ``ProfileEdit.lines``
and asks in between. A profile is never given a second assignment of the variable.
"""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from fabricgym._config.installation.locate import BOOTSTRAP_ENV

BEGIN_MARKER = "# >>> fabricgym bootstrap directory >>>"
END_MARKER = "# <<< fabricgym bootstrap directory <<<"

_BASH_FILES = (".bash_profile", ".bash_login", ".profile")

# The variable assigned anywhere on a line: `VAR=`, `export VAR=`, `readonly VAR=`,
# `declare -gx VAR=`, `cond && export VAR=`, `export PATH=x VAR=y`, `export "VAR=y"`,
# `VAR+=y`. A false match only makes the edit `foreign`, which is harmless; a missed
# one would append a second.
_ASSIGNMENT = re.compile(rf"(?:^|[\s;&|(])[\"']?{BOOTSTRAP_ENV}\+?=")

Action = Literal["append", "replace", "noop", "foreign", "print-only"]


@dataclass(frozen=True)
class ProfileEdit:
    """What to do to one profile file.

    ``path`` is ``None`` for ``print-only`` (a shell we do not edit for). ``lines`` is
    the full three-line block the install wants in the file. ``existing`` holds the
    user's own lines the CLI should show beside it: the assignment left alone for
    ``foreign``, the old ``export`` line(s) for ``replace``.
    """

    path: Path | None
    action: Action
    lines: str
    existing: tuple[str, ...] = ()


def profile_file(shell: str, home: Path) -> Path | None:
    """The file to edit for ``$SHELL`` ``shell``, or ``None`` for a shell we only print for."""
    name = Path(shell).name
    if name == "zsh":
        return home / ".zshenv"
    if name == "bash":
        for candidate in _BASH_FILES:
            # exists() follows links, so a dangling symlink is skipped, as bash does.
            if (home / candidate).exists():
                return home / candidate
        return home / ".profile"
    return None


def _quote(path: Path) -> str:
    escaped = re.sub(r'(["\\$`])', r"\\\1", str(path))
    return f'"{escaped}"'


def _export_line(bootstrap_dir: Path) -> str:
    return f"export {BOOTSTRAP_ENV}={_quote(bootstrap_dir)}"


def _block(bootstrap_dir: Path) -> str:
    return f"{BEGIN_MARKER}\n{_export_line(bootstrap_dir)}\n{END_MARKER}\n"


def _read(path: Path) -> str:
    try:
        with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
            return f.read()
    except FileNotFoundError:
        return ""


@dataclass(frozen=True)
class _Scan:
    outside: tuple[str, ...]  # assignments outside any block
    blocks: tuple[tuple[int, int], ...]  # (begin, end) line indexes of each block
    inside: tuple[str, ...]  # stripped lines inside blocks
    damaged: bool  # an unterminated or stray marker


def _scan(lines: list[str]) -> _Scan:
    outside: list[str] = []
    inside: list[str] = []
    blocks: list[tuple[int, int]] = []
    begin: int | None = None
    damaged = False
    for i, raw in enumerate(lines):
        line = raw.rstrip("\r\n")
        if line.strip() == BEGIN_MARKER:
            damaged |= begin is not None
            begin = i
        elif line.strip() == END_MARKER:
            if begin is None:
                damaged = True
            else:
                blocks.append((begin, i))
                begin = None
        elif begin is not None:
            inside.append(line)
        elif not line.lstrip().startswith("#") and _ASSIGNMENT.search(line):
            outside.append(line)
    return _Scan(tuple(outside), tuple(blocks), tuple(inside), damaged or begin is not None)


def plan_profile_edit(path: Path | None, bootstrap_dir: Path) -> ProfileEdit:
    """Decide the edit that puts ``bootstrap_dir`` in ``path``'s profile block.

    ``foreign`` means the file assigns the variable outside our block (or holds a
    damaged or repeated block): it is left untouched rather than guessed at.
    """
    block = _block(bootstrap_dir)
    if path is None:
        return ProfileEdit(None, "print-only", block)
    scan = _scan(_read(path).splitlines(keepends=True))
    if scan.outside or scan.damaged or len(scan.blocks) > 1:
        existing = scan.outside or scan.inside
        return ProfileEdit(path, "foreign", block, existing)
    if not scan.blocks:
        return ProfileEdit(path, "append", block)
    inside = tuple(line for line in scan.inside if line.strip())
    if inside == (_export_line(bootstrap_dir),):
        return ProfileEdit(path, "noop", block)
    return ProfileEdit(path, "replace", block, inside)


def apply_profile_edit(edit: ProfileEdit) -> None:
    """Write ``edit``. ``noop``, ``foreign`` and ``print-only`` write nothing.

    The write goes to a temporary file beside the target and is renamed over it; the
    mode is kept and a symlink is followed, so the link itself remains.
    """
    if edit.path is None or edit.action not in ("append", "replace"):
        return
    target = edit.path.resolve()
    text = _read(target)
    eol = "\r\n" if "\r\n" in text else "\n"
    if edit.action == "append":
        new = text + ("" if not text or text.endswith("\n") else eol) + _with_eol(edit.lines, eol)
    else:
        lines = text.splitlines(keepends=True)
        scan = _scan(lines)
        if len(scan.blocks) != 1 or scan.damaged or scan.outside:
            raise ValueError(f"{target} changed since the edit was planned")
        begin, end = scan.blocks[0]
        # Only the lines between the markers change.
        new_inner = _with_eol(edit.lines, eol).splitlines(keepends=True)[1:-1]
        new = "".join(lines[: begin + 1] + new_inner + lines[end:])
    _write(target, new)


def _with_eol(text: str, eol: str) -> str:
    return text.replace("\n", eol)


def _write(target: Path, text: str) -> None:
    mode = target.stat().st_mode & 0o7777 if target.exists() else 0o644
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
