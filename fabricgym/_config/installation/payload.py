"""The payload: which repository files setup ships, and where they come from.

A wheel carries the payload as package data under ``fabricgym/_payload``; an
editable install reads the same files from the clone's working tree
(docs/site/contributing/design/installation.md#d12). Workspace-relative paths mirror the
repository's, so ``fabric/profiles/x.yaml`` lands at the same path in the
workspace.

Personal files never ship: a ``.local.`` file that is not an ``*.example``
template belongs to the user, and editor and build leftovers are noise.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from packaging.utils import canonicalize_name

from fabricgym._utils.plugin_namespaces import CORE_PACKAGE

_PACKAGE_PAYLOAD: Final = Path(__file__).resolve().parents[2] / "_payload"
_CLONE_ROOT: Final = Path(__file__).resolve().parents[3]

# Copied into the workspace and hashed. Directories ship every file below them.
# fabric/'s bound/, deployed/ and credentials/ are repository fixtures and stay out.
SHIPPED: Final[tuple[str, ...]] = (
    # The installation description, at the workspace root: tools read it
    # instead of guessing the layout (fabricgym._cli._installation_description).
    "fabricgym-schema.json",
    "fabric/profiles",
    "fabric/platforms",
    "fabric/configs",
    "fabric/schemas",
    "fabric/examples",
    "config/schemas",
    "config/fabricgym.yaml",
    "config/port_forward.yaml",
    "config/fabricgym.local.yaml.example",
    "config/labs.yaml.example",
    "config/port_forward.local.yaml.example",
    # telemetry/ is listed piece by piece, not as one directory: FabricGym
    # writes generated files into the workspace's telemetry/ (gnmic.yaml, which
    # carries device credentials, and prometheus/scrape.d/), and in a clone the
    # workspace is the repository, so a whole-directory entry would ship them
    # and the wheel build (which mirrors this list) would package them.
    "telemetry/attached",
    "telemetry/docker-compose.yml",
    "telemetry/exporters",
    "telemetry/gnmi-exporter",
    "telemetry/netdev-exporter",
    "telemetry/prometheus/prometheus.yml",
    "telemetry/prometheus/recording_rules.yml",
)

# Assets that stay in the wheel and are read in place, never copied; none today.
PACKAGED_ASSETS: Final[tuple[str, ...]] = ()

_NOISE_DIRS: Final = frozenset({"__pycache__", ".DS_Store"})
_NOISE_SUFFIXES: Final = frozenset({".pyc", ".backup"})


@dataclass(frozen=True)
class PayloadSource:
    root: Path
    kind: Literal["package", "tree"]


def payload_source() -> PayloadSource:
    """The wheel's package data when present, else the editable clone's root."""
    if _PACKAGE_PAYLOAD.is_dir():
        return PayloadSource(_PACKAGE_PAYLOAD, "package")
    return PayloadSource(_CLONE_ROOT, "tree")


def is_editable() -> bool:
    return payload_source().kind == "tree"


def _is_payload_file(path: Path) -> bool:
    name = path.name
    if ".local." in name and not name.endswith(".example"):
        return False
    return path.suffix not in _NOISE_SUFFIXES and not _NOISE_DIRS.intersection(path.parts)


def _tracked(root: Path) -> set[str]:
    """The shipped paths git tracks under ``root``; raises unless ``root`` is a
    git work tree, since a generator that silently fell back to the walk would
    pick up ignored files again."""
    if not (root / ".git").exists():
        raise ValueError(f"{root} is not a git work tree; tracked files need a clone")
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--", *SHIPPED],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return {p for p in out.split("\0") if p}


def shipped_files(source: PayloadSource, *, tracked_only: bool = False) -> dict[str, Path]:
    """Workspace-relative path to absolute source path, for every shipped file.

    ``tracked_only`` keeps only the files git tracks in a clone, so a build
    product under a shipped directory or a scratch file stays out. The
    generated installation description uses it, so the committed file is the
    same on every checkout. Setup and its refresh walk the files, with no
    subprocess: they run on every command."""
    tracked = _tracked(source.root) if tracked_only else None
    found: dict[str, Path] = {}
    for entry in SHIPPED:
        base = source.root / entry
        candidates = sorted(base.rglob("*")) if base.is_dir() else [base]
        for path in candidates:
            rel = path.relative_to(source.root)
            if tracked is not None and rel.as_posix() not in tracked:
                continue
            if path.is_file() and _is_payload_file(rel):
                found[rel.as_posix()] = path
    return found


# Equal to nos_registry.ENTRY_POINT_GROUP; this layer cannot import the registry, so
# tests/unit/config/test_shipped_nos_files.py asserts the two match.
NOS_GROUP: Final = "fabricgym.nos"


def nos_shipped_files() -> dict[str, Path]:
    """Workspace files the NOS packages inside core's own distribution ship.

    Each such package's ``NosDefinition.shipped_files`` maps workspace-relative
    paths to files in the package, so the same paths land in the workspace whether
    core runs from a clone or a wheel. A NOS plugin from another distribution ships
    through its own setup component, so only entry points of core's distribution
    count. This is foundation code and reads the entry points directly rather than
    the NOS registry.

    Raises:
        RuntimeError: A core-distribution NOS package fails to load. Skipping it
            would shrink core's shipped set, and a refresh would delete its files
            from the workspace. Also when two of them ship one workspace path.
    """
    found: dict[str, Path] = {}
    owner: dict[str, str] = {}
    for ep in importlib.metadata.entry_points(group=NOS_GROUP):
        if ep.dist is None or canonicalize_name(ep.dist.name) != CORE_PACKAGE:
            continue
        try:
            provider = ep.load().shipped_files
            files = provider() if provider is not None else {}
        except Exception as exc:
            raise RuntimeError(f"core's NOS package {ep.name!r} failed to load: {exc}") from exc
        for rel, path in files.items():
            if rel in owner and owner[rel] != ep.name:
                raise RuntimeError(
                    f"core's NOS packages {owner[rel]!r} and {ep.name!r} both ship {rel!r}"
                )
            owner[rel] = ep.name
            found[rel] = path
    return found


def core_shipped_files(source: PayloadSource, *, tracked_only: bool = False) -> dict[str, Path]:
    """``shipped_files`` plus the files core's in-wheel NOS packages ship.

    A walk of a clone (``source.kind == "tree"`` without ``tracked_only``) finds
    the git-ignored workspace copies of the NOS files the clone carries, at the
    NOS files' own paths; the NOS package's file wins there. Anywhere else (a
    wheel's package data, or a clone's tracked files) a path both ship is a
    packaging error and raises ``RuntimeError``.
    """
    walked = shipped_files(source, tracked_only=tracked_only)
    nos = nos_shipped_files()
    if source.kind != "tree" or tracked_only:
        both = sorted(set(walked) & set(nos))
        if both:
            raise RuntimeError(
                f"{both[0]!r} ships both from core's payload and from a core NOS package"
            )
    return {**walked, **nos}


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fingerprint(shipped: Mapping[str, Path]) -> str:
    """A hash of every shipped file's name and hash, independent of order."""
    digest = hashlib.sha256()
    for name in sorted(shipped):
        digest.update(f"{name}\0{file_hash(shipped[name])}\n".encode())
    return digest.hexdigest()
