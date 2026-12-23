"""Refresh a workspace's copies of shipped files by hash, never losing the user's.

docs/site/contributing/design/installation.md#versions. ``files`` maps workspace-relative path to
the hash recorded when the file was copied; ``shipped`` maps the same paths to the
payload files to copy from. The rules, per path:

- Same file as its payload source (a clone): not copied, hashed or recorded.
- A ``.local.`` file that is not an ``*.example`` template: never written or removed.
- Shipped, recorded, current hash equal to the recorded one: replaced if the shipped
  content changed.
- Shipped, recorded, current content equal to the shipped content: up to date, and the
  shipped hash is recorded. Checked first, so a developer's matching edit is not "yours".
- Shipped, recorded, otherwise: yours. Left alone, with ``<name>.shipped`` written beside.
- Shipped, not recorded (or recorded but deleted): added, unless it collides with something of
  the user's (see ``refresh_files``).
- Recorded, no longer shipped: removed if unmodified, else left, reported, and forgotten.
- A stale ``<name>.shipped`` beside a file that became up to date, was updated or removed is
  deleted, but only if its content equals the old or new shipped version (so one the user
  edited or made themselves stays).
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from fabricgym._config.installation.payload import file_hash

_FABRIC = "fabric"


@dataclass
class RefreshReport:
    """What a refresh of the workspace's shipped files did; paths are workspace-relative.

    A refresh never overwrites or removes a file you changed: such a file is
    listed in `kept_modified`, and a new shipped file whose name one of yours
    already has is listed in `skipped_collisions` instead of being added.

    Since: v1.0.0
    """

    added: list[str] = field(default_factory=list)
    """New shipped files copied in."""
    updated: list[str] = field(default_factory=list)
    """Unmodified files replaced with a changed shipped version."""
    removed: list[str] = field(default_factory=list)
    """Unmodified files no longer shipped, deleted."""
    kept_modified: list[str] = field(default_factory=list)
    """Files you changed, left alone; the shipped version is beside each as
    `<name>.shipped` while it is still shipped."""
    skipped_collisions: list[tuple[str, str]] = field(default_factory=list)
    """New shipped files not added, as (shipped path, your file that has its name)."""
    unchanged: list[str] = field(default_factory=list)
    """Files already equal to the shipped version."""


def _is_personal(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return ".local." in name and not name.endswith(".example")


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _lab_collision(rel: str, lab_fabric_dirs: Sequence[Path]) -> str | None:
    """The lab-dir file that would make the shipped ``fabric/<kind>/<name>.yaml`` ambiguous.

    The resolver finds a named file as ``<fabric dir>/<kind>/<name>.yaml`` in each root
    (the workspace and the lab dirs) and requires exactly one, so a same-named file in a
    lab dir's ``fabric/<kind>/`` is a collision. Only files directly under ``<kind>`` take
    part; nested paths are not looked up by name.
    """
    parts = rel.split("/")
    if len(parts) != 3 or parts[0] != _FABRIC or not rel.endswith(".yaml"):
        return None
    for lab in lab_fabric_dirs:
        candidate = lab / parts[1] / parts[2]
        if candidate.is_file():
            return str(candidate)
    return None


def _drop_stale_beside(dest: Path, *hashes: str) -> None:
    """Delete ``<dest>.shipped`` if it is a shipped version we wrote (hash in ``hashes``)."""
    beside = dest.with_name(f"{dest.name}.shipped")
    if beside.is_file() and not beside.is_symlink() and file_hash(beside) in hashes:
        beside.unlink()


def _write(source: Path, dest: Path) -> None:
    """Copy with the source's mode; replace ``dest`` itself, never write through a link."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.")
    os.close(fd)
    try:
        shutil.copyfile(source, tmp)
        shutil.copymode(source, tmp)
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def refresh_files(
    workspace: Path,
    files: dict[str, str],
    shipped: Mapping[str, Path],
    *,
    lab_fabric_dirs: Sequence[Path] = (),
    dry_run: bool = False,
) -> tuple[dict[str, str], RefreshReport]:
    """Bring ``workspace`` up to date with ``shipped``; return the new recorded hashes.

    ``lab_fabric_dirs`` are the ``fabric/`` directories of lab hierarchies the resolver
    reads beside the workspace's. A new shipped file collides, and is skipped and reported
    as ``(shipped path, the user's path)``, when something not recorded already sits at its
    path in the workspace, or a lab dir holds a file of the same ``<kind>/<name>.yaml``
    (see ``_lab_collision``). An unrecorded file whose content equals the shipped one is
    adopted as up to date. A recorded file the user deleted is restored, after the same
    lab check.
    """
    report = RefreshReport()
    new_files: dict[str, str] = {}

    for rel in sorted(shipped):
        source = shipped[rel]
        if _is_personal(rel):
            continue
        dest = workspace / rel
        if dest.exists() and _same_file(source, dest):
            continue
        shipped_hash = file_hash(source)
        recorded = files.get(rel)

        if not dest.exists() and not dest.is_symlink():
            other = _lab_collision(rel, lab_fabric_dirs)
            if other is not None:
                report.skipped_collisions.append((rel, other))
                continue
            if not dry_run:
                _write(source, dest)
            report.added.append(rel)
            new_files[rel] = shipped_hash
            continue

        if not dest.is_file():
            report.skipped_collisions.append((rel, rel))
            continue

        current = file_hash(dest)
        if current == shipped_hash:
            if not dry_run and recorded is not None:
                _drop_stale_beside(dest, shipped_hash, recorded)
            report.unchanged.append(rel)
            new_files[rel] = shipped_hash
        elif recorded is None:
            report.skipped_collisions.append((rel, rel))
        elif current == recorded:
            if not dry_run:
                _write(source, dest)
                _drop_stale_beside(dest, shipped_hash, recorded)
            report.updated.append(rel)
            new_files[rel] = shipped_hash
        else:
            if not dry_run:
                _write(source, dest.with_name(f"{dest.name}.shipped"))
            report.kept_modified.append(rel)
            new_files[rel] = recorded

    for rel, recorded in sorted(files.items()):
        if rel in shipped or _is_personal(rel):
            continue
        dest = workspace / rel
        if not dest.is_file():
            continue
        if file_hash(dest) == recorded:
            if not dry_run:
                dest.unlink()
                _drop_stale_beside(dest, recorded)
            report.removed.append(rel)
        else:
            report.kept_modified.append(rel)

    return new_files, report
