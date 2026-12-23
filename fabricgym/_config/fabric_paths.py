"""Fabric file hierarchies.

Reads ``config/labs.yaml`` in the workspace (gitignored)::

    lab_dirs:                 # lab repo roots; fabric/ is implied
      - ~/labs/lab-a-fabricgym
      - ~/labs/lab-b-fabricgym

Every hierarchy has the shape ``<root>/fabric/<kind>/``. The workspace's own
``fabric/`` is the library: always searched, never listed. With no config
file there are no lab dirs and the library is also the write target. Order
carries no meaning: every by-name lookup resolves by uniqueness. See
docs/site/contributing/design/fabric-model.md#lab-dirs.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

import yaml

CONFIG_FILENAME = "config/labs.yaml"
DEFAULT_SUBDIR = "fabric"
_LEGACY_KEYS = ("write_path", "read_paths")


class FabricPathsError(ValueError):
    """Raised when ``config/labs.yaml`` is malformed or inconsistent."""


class LabDirError(FabricPathsError):
    """A write target could not be chosen, or --lab-dir names an unusable dir."""


class ReservedTopologyName(FabricPathsError):
    """A file uses a topology name FabricGym reserves for a built-in."""


LOCALHOST = "localhost"
RESERVED_TOPOLOGY_NAMES: frozenset[str] = frozenset({LOCALHOST})
"""Topology names FabricGym reserves for its built-ins (``fabricgym._domain.fabric.builtin``)."""


def is_reserved(name: str) -> bool:
    """``localhost`` and ``localhost@<site>`` are reserved."""
    return name.split("@", 1)[0] in RESERVED_TOPOLOGY_NAMES


_RESERVED_LINE = re.compile(r"^(?:name|fabric):\s*['\"]?localhost(?:@[^'\"\s]*)?['\"]?\s*$", re.M)


def check_reserved_names(paths: FabricPaths) -> None:
    """Fail if any spec, bound or deployed file claims a reserved topology name."""
    hits: list[Path] = []
    for h in paths.hierarchies:
        for kind in ("specs", "bound", "deployed"):
            d = h.fabric_dir / kind
            if not d.is_dir():
                continue
            for f in sorted(d.glob("*.yaml")):
                try:
                    text = f.read_text()
                except (OSError, UnicodeDecodeError):
                    continue
                if is_reserved(f.stem) or _RESERVED_LINE.search(text):
                    hits.append(f)
    if hits:
        raise ReservedTopologyName(
            "'localhost' is the built-in topology's name and no file may use it: "
            + ", ".join(str(p) for p in hits)
            + ". Rename the topology (and its file)."
        )


class FabricLabelAmbiguous(RuntimeError):
    """A label matched files in more than one place."""

    def __init__(self, value: str, matches: list[Path], tips: list[str]) -> None:
        self.matches = matches
        self.tips = tips
        listing = "\n".join(f"  {m}  ->  {t}" for m, t in zip(matches, tips, strict=True))
        super().__init__(
            f"'{value}' matches {len(matches)} files; give more of the path, e.g.:\n{listing}"
        )


def _abs(p: Path) -> Path:
    """Absolute, normalized, symlinks NOT resolved (sandboxes symlink subdirs)."""
    return Path(os.path.abspath(p.expanduser()))


def _label_parts(value: str) -> tuple[str, ...]:
    parts = Path(value).parts
    if parts and parts[-1].endswith(".yaml"):
        parts = (*parts[:-1], parts[-1][: -len(".yaml")])
    return parts


def _file_parts(f: Path) -> tuple[str, ...]:
    parts = _abs(f).parts
    return (*parts[:-1], f.stem if f.suffix == ".yaml" else f.name)


def _shortest_unique_tips(matches: list[Path]) -> list[str]:
    all_parts = [_file_parts(m) for m in matches]
    tips: list[str] = []
    for i, parts in enumerate(all_parts):
        found_unique = False
        for k in range(1, len(parts) + 1):
            tail = parts[-k:]
            if sum(1 for other in all_parts if other[-k:] == tail) == 1:
                tips.append("/".join(tail))
                found_unique = True
                break
        if not found_unique:
            # No unique tail length; fall back to full path string
            tips.append(str(matches[i]))
    return tips


def resolve_label(
    paths: FabricPaths, value: str, kind: str, *, extra_dirs: Iterable[Path] = ()
) -> Path:
    """Resolve a primary input given on the command line, by uniqueness."""
    check_reserved_names(paths)
    exact = Path(value).expanduser()
    if exact.is_file():
        return exact
    want = _label_parts(value)
    dirs = [h.fabric_dir / kind for h in paths.hierarchies] + list(extra_dirs)
    matches: list[Path] = []
    seen: set[Path] = set()
    for d in dirs:
        if not d.is_dir():
            continue
        for f in sorted(d.iterdir()):
            # Only consider .yaml files; dedupe by absolute path
            if f.is_file() and f.suffix == ".yaml" and _file_parts(f)[-len(want) :] == want:
                abs_f = _abs(f)
                if abs_f not in seen:
                    matches.append(f)
                    seen.add(abs_f)
    if len(matches) > 1:
        raise FabricLabelAmbiguous(value, matches, _shortest_unique_tips(matches))
    if not matches:
        raise FabricNameNotFound(
            f"{kind} '{value}' not found. Searched: {', '.join(str(d) for d in dirs)}"
        )
    return matches[0]


@dataclass(frozen=True)
class Hierarchy:
    """One ``<root>/fabric`` tree: a lab repo, or the library (the workspace)."""

    fabric_dir: Path
    is_library: bool = False

    @property
    def root(self) -> Path:
        return self.fabric_dir.parent

    def contains(self, path: Path) -> bool:
        try:
            _abs(path).relative_to(_abs(self.fabric_dir))
        except ValueError:
            return False
        return True


@dataclass(frozen=True)
class FabricPaths:
    """The library plus the configured lab hierarchies."""

    library: Hierarchy
    labs: tuple[Hierarchy, ...] = ()

    @property
    def hierarchies(self) -> tuple[Hierarchy, ...]:
        return (*self.labs, self.library)

    def hierarchy_of(self, path: Path) -> Optional[Hierarchy]:
        for h in self.hierarchies:
            if h.contains(path):
                return h
        return None

    def fabric_dirs(self) -> list[Path]:
        return [h.fabric_dir for h in self.hierarchies]

    def scoped_read_dirs(self, h: Hierarchy) -> ScopedReadDirs:
        dirs = [h.fabric_dir] if h.is_library else [h.fabric_dir, self.library.fabric_dir]
        others = [lab.fabric_dir for lab in self.labs if lab != h]
        return ScopedReadDirs(dirs, elsewhere=others)

    def write_target_without_input(self, lab_dir: Optional[Path]) -> Hierarchy:
        """Where a command with no lab input writes (init, import).

        ``lab_dir`` names a configured lab's root, or the workspace root for the
        library (Studio's Workspace lab passes it like any lab's).
        """
        if lab_dir is not None:
            want = _abs(lab_dir)
            for h in (*self.labs, self.library):
                if _abs(h.root) == want:
                    return h
            if want.name == DEFAULT_SUBDIR and any(
                _abs(h.root) == want.parent for h in (*self.labs, self.library)
            ):
                raise LabDirError(
                    f"--lab-dir takes the lab root; drop the trailing /fabric: {want.parent}"
                )
            raise LabDirError(
                f"--lab-dir {lab_dir} is not a configured lab dir; add it to lab_dirs in "
                f"{CONFIG_FILENAME}, or a file written there would never be read back"
            )
        if not self.labs:
            return self.library
        if len(self.labs) == 1:
            return self.labs[0]
        roots = ", ".join(str(lab.root) for lab in self.labs)
        raise LabDirError(
            f"several lab dirs are configured ({roots}); pass --lab-dir <lab root> to "
            f"choose which one this command uses"
        )


def _resolve_path(value: object, cwd: Path, field: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise FabricPathsError(
            f"{CONFIG_FILENAME}: '{field}' entries must be non-empty strings, got {value!r}"
        )
    p = Path(value).expanduser()
    if not p.is_absolute():
        p = cwd / p
    return _abs(p)


def _migration_message(config_path: Path, data: dict, cwd: Path) -> str:
    raw: list[str] = []
    if isinstance(data.get("write_path"), str):
        raw.append(data["write_path"])
    if isinstance(data.get("read_paths"), list):
        raw.extend(v for v in data["read_paths"] if isinstance(v, str))
    library_root = _abs(cwd)
    shown: list[str] = []
    seen: set[Path] = set()
    for text in raw:
        stripped = text.rstrip("/")
        root_text = stripped[: -len("/fabric")] if stripped.endswith("/fabric") else stripped
        if stripped in ("fabric", "./fabric"):
            root_text = "."
        root = _resolve_path(root_text, cwd, "lab_dirs")
        if root == library_root or root in seen:
            continue
        seen.add(root)
        shown.append(root_text)
    block = "lab_dirs:\n" + "".join(f"  - {t}\n" for t in shown) if shown else "lab_dirs: []\n"
    return (
        f"{config_path}: 'write_path' and 'read_paths' were replaced by 'lab_dirs' "
        f"(a list of lab repo roots; fabric/ is implied, and the workspace's own "
        f"fabric/ is always searched). Replace them with:\n\n{block}"
    )


def _reject_nesting(config_path: Path, cwd: Path, labs: list[Hierarchy]) -> None:
    roots = [("the workspace", _abs(cwd))] + [(str(h.root), _abs(h.root)) for h in labs]
    for i, (name_a, a) in enumerate(roots):
        for name_b, b in roots[i + 1 :]:
            if a == b and i == 0:
                raise FabricPathsError(
                    f"{config_path}: lab dir {name_b} is the workspace itself; lab dirs "
                    f"must not be nested with each other or the workspace"
                )
            if a == b:
                raise FabricPathsError(f"{config_path}: lab dir {name_b} is listed twice")
            if a.is_relative_to(b) or b.is_relative_to(a):
                raise FabricPathsError(
                    f"{config_path}: {name_a} and {name_b} are nested; lab dirs must not "
                    f"contain each other or the workspace"
                )


def read_lab_dirs(config_path: Path, base: Path) -> list[Path]:
    """The lab roots a lab-dirs file lists, each checked to hold a ``fabric/``.

    Relative entries resolve against ``base``. Raises ``FabricPathsError`` for a
    malformed file, the retired ``write_path``/``read_paths`` keys, or an entry with
    no ``fabric/``; nesting is the caller's check."""
    try:
        data = yaml.safe_load(config_path.read_text())
    except yaml.YAMLError as exc:
        raise FabricPathsError(f"{config_path}: invalid YAML ({exc})") from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise FabricPathsError(
            f"{config_path}: expected a mapping at top level, got {type(data).__name__}"
        )
    if any(k in data for k in _LEGACY_KEYS):
        raise FabricPathsError(_migration_message(config_path, data, base))
    for key in data:
        if key != "lab_dirs":
            raise FabricPathsError(f"{config_path}: unknown key '{key}' (expected 'lab_dirs')")

    raw = data.get("lab_dirs", [])
    if not isinstance(raw, list):
        raise FabricPathsError(
            f"{config_path}: 'lab_dirs' must be a list, got {type(raw).__name__}"
        )
    roots: list[Path] = []
    for value in raw:
        root = _resolve_path(value, base, "lab_dirs")
        if not (root / DEFAULT_SUBDIR).is_dir():
            if root.name == DEFAULT_SUBDIR:
                raise FabricPathsError(
                    f"{config_path}: lab dir {value!r} has no fabric/ subdirectory. "
                    f"List the lab repo root and drop the trailing /fabric: {root.parent}"
                )
            raise FabricPathsError(
                f"{config_path}: lab dir {value!r} ({root}) has no fabric/ subdirectory"
            )
        roots.append(root)
    return roots


def load_fabric_paths(cwd: Optional[Path] = None) -> FabricPaths:
    """Read and validate ``config/labs.yaml``. Library-only when absent.

    The library is ``<cwd>/fabric`` and the lab dirs come from ``<cwd>/config/labs.yaml``,
    whose relative entries resolve against ``<cwd>``. ``cwd`` defaults to the workspace of the installation (raising ``NoInstallationError`` when
    there is none). An explicit root needs no installation."""
    if cwd is None:
        from fabricgym._config.installation.api import current

        cwd = current().workspace
    library = Hierarchy(fabric_dir=_abs(cwd / DEFAULT_SUBDIR), is_library=True)
    config_path = cwd / CONFIG_FILENAME
    if not config_path.is_file():
        return FabricPaths(library=library)

    labs = [Hierarchy(fabric_dir=lab / DEFAULT_SUBDIR) for lab in read_lab_dirs(config_path, cwd)]
    _reject_nesting(config_path, cwd, labs)
    return FabricPaths(library=library, labs=tuple(labs))


class FabricNameNotFound(FileNotFoundError):
    """A shipped-blob name resolved in zero search roots."""


class FabricNameConflict(RuntimeError):
    """A shipped-blob name resolved in more than one search root."""


class FabricNameCrossHierarchy(FabricNameNotFound):
    """A name absent from the command's hierarchy but present in another lab dir."""


class ScopedReadDirs(list[Path]):
    """Read dirs for one hierarchy, carrying the other labs' dirs.

    Behaves as the plain ``list[Path]`` domain code already accepts; the extra
    ``elsewhere`` lets ``resolve_named`` say where a missing name actually is.
    """

    def __init__(self, dirs: Iterable[Path], elsewhere: Iterable[Path] = ()) -> None:
        super().__init__(dirs)
        self.elsewhere: tuple[Path, ...] = tuple(elsewhere)


def resolve_named(
    kind: str, name: str, read_dirs: Iterable[Path], *, suffix: str = ".yaml"
) -> Path:
    """Resolve <dir>/<kind>/<name><suffix> across read_dirs by uniqueness.

    Exactly one match -> return it. Zero -> FabricNameNotFound. More than one
    -> FabricNameConflict (a blob name must be unique across roots; a variant
    gets a new name, it never shadows another by order).
    """
    matches: list[Path] = []
    searched: list[Path] = []
    searched_roots: list[Path] = []
    for base in read_dirs:
        searched_roots.append(base)
        candidate = base / kind / f"{name}{suffix}"
        searched.append(candidate)
        if candidate.is_file():
            matches.append(candidate)
    if len(matches) > 1:
        joined = ", ".join(str(m) for m in matches)
        raise FabricNameConflict(
            f"{kind} '{name}' resolves in multiple roots: {joined}. "
            f"Rename one — a custom variant takes a new name, it does not shadow "
            f"a shipped name by search order."
        )
    if not matches:
        elsewhere = getattr(read_dirs, "elsewhere", ())
        found = [
            base / kind / f"{name}{suffix}"
            for base in elsewhere
            if (base / kind / f"{name}{suffix}").is_file()
        ]
        scope = ", ".join(str(d) for d in searched_roots)
        if found:
            raise FabricNameCrossHierarchy(
                f"{kind} '{name}' is not in this command's hierarchy ({scope}) but exists "
                f"in another lab dir: {', '.join(str(f) for f in found)}. One command never "
                f"reads across two lab dirs; move or copy it into the same lab."
            )
        tried = ", ".join(str(s) for s in searched)
        raise FabricNameNotFound(f"{kind} '{name}' not found. Tried: {tried}")
    return matches[0]
