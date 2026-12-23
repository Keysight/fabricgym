"""The lab's files and every reference between them, as the description names them.

A kind's description entry lists its ``references``: slash paths (``*`` for any
key or list index) to fields whose value names a file of another kind, or, with
``entry_of``, an entry inside the file another field of the same file names (a
login inside the site's credential store). This module walks each lab file's
fields along those paths and resolves every value it finds, across the lab and
the workspace as core resolves a name.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import ValidationError

from fabricgym._domain.fabric.credentials import CredentialStore
from fabricgym._domain.fabric.layout import classify, kind_named

from .models import Edge

State = Literal["present", "missing", "broken"]


def safe_error(exc: BaseException) -> str:
    """An error, said without quoting the file it came from.

    Lab files hold secrets (a credential store's passwords), and both PyYAML's
    and pydantic's messages quote the input. A YAML error is its problem and
    line; a validation error each location and error type; anything else its
    exception type.
    """
    if isinstance(exc, ValidationError):
        return "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or '(top level)'}: {e['type']}"
            for e in exc.errors()
        )
    if isinstance(exc, yaml.MarkedYAMLError):
        line = f" (line {exc.problem_mark.line + 1})" if exc.problem_mark is not None else ""
        return f"{exc.problem or 'not valid YAML'}{line}"
    if isinstance(exc, yaml.YAMLError):
        return "not valid YAML"
    return type(exc).__name__


@dataclass
class LabFile:
    """A kinded file under a ``fabric/`` directory, read once."""

    kind: str
    parts: dict[str, str]
    rel: str
    path: Path
    data: Any = None
    error: str | None = None

    @classmethod
    def read(cls, kind: str, parts: dict[str, str], rel: str, path: Path) -> LabFile:
        f = cls(kind, parts, rel, path)
        try:
            f.data = yaml.safe_load(path.read_text())
        except (OSError, yaml.YAMLError) as exc:
            f.error = f"does not parse: {safe_error(exc)}"
        return f


@dataclass
class Located:
    """Where a name of a kind resolves: its path relative to its ``fabric/`` dir."""

    rel: str
    path: Path | None
    state: State
    reason: str | None


@dataclass
class Ref:
    """One reference found in a lab file: the edge, plus what the needs report about it."""

    edge: Edge
    kind: str
    value: str
    state: State
    reason: str | None
    entry: bool
    target: Path | None = None
    """The file the reference resolved to, when it did."""


def scan(fabric_dir: Path) -> list[LabFile]:
    """Every kinded file under ``fabric_dir``, sorted by relative path."""
    out = []
    for path in sorted(fabric_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(fabric_dir).as_posix()
        found = classify(rel)
        if found is not None:
            kind, parts = found
            out.append(LabFile.read(kind.kind, parts, rel, path))
    return out


def locate(kind: str, name: str, read_dirs: Sequence[Path]) -> Located:
    """Resolve ``name`` of ``kind`` across ``read_dirs`` by uniqueness, as core does.

    A miss names the path the file would have in the first read dir (the lab).
    """
    fk = kind_named(kind)
    rels = [p.format(**dict.fromkeys(p.parts, name)) for p in fk.patterns if len(p.parts) == 1]
    found = [(d, rel) for d in read_dirs for rel in rels if (d / rel).is_file()]
    if len(found) > 1:
        where = ", ".join(str(d / rel) for d, rel in found)
        return Located(found[0][1], found[0][0] / found[0][1], "broken", f"resolves twice: {where}")
    if not found:
        return Located(rels[0], None, "missing", None)
    d, rel = found[0]
    return Located(rel, d / rel, "present", None)


def walk(data: Any, path: str) -> Iterator[tuple[str, Any]]:
    """The (concrete slash path, value) pairs ``path`` reaches in ``data``."""

    def _go(node: Any, segs: list[str], done: list[str]) -> Iterator[tuple[str, Any]]:
        if not segs:
            yield "/".join(done), node
            return
        head, rest = segs[0], segs[1:]
        if isinstance(node, Mapping):
            keys = [str(k) for k in node] if head == "*" else [head] if head in node else []
            for k in keys:
                yield from _go(node[k], rest, [*done, k])
        elif isinstance(node, list) and head == "*":
            for i, item in enumerate(node):
                yield from _go(item, rest, [*done, str(i)])

    yield from _go(data, path.split("/"), [])


class _Stores:
    """Credential stores, loaded once each: their entry names, or why they do not load."""

    def __init__(self) -> None:
        self._cache: dict[Path, tuple[set[str] | None, str | None]] = {}

    def entries(self, path: Path) -> tuple[set[str] | None, str | None]:
        if path not in self._cache:
            try:
                self._cache[path] = (CredentialStore.load_yaml(path).names(), None)
            except Exception as exc:  # any store that does not load is broken, with why
                self._cache[path] = (None, f"does not load: {_store_error(exc)}")
        return self._cache[path]


def _store_error(exc: BaseException) -> str:
    # `from_dict` names the entry and its method; say what is wrong without either.
    if not isinstance(exc, ValidationError) and str(exc).startswith("Unknown credential method"):
        return "an entry's `method` is not a supported credential type"
    if isinstance(exc, AttributeError | TypeError):
        return "it is not a mapping of `credentials:` entries"
    return safe_error(exc)


def store_state(path: Path, stores: _Stores) -> tuple[State, str | None]:
    names, error = stores.entries(path)
    return ("broken", error) if names is None else ("present", None)


def references(
    files: Sequence[LabFile],
    kinds: Mapping[str, Mapping[str, Any]],
    read_dirs: Sequence[Path],
) -> list[Ref]:
    """Every reference the description names, in every file of ``files``."""
    stores = _Stores()
    out: list[Ref] = []
    for f in files:
        if f.error is not None or not isinstance(f.data, Mapping):
            continue
        decls = kinds.get(f.kind, {}).get("references", [])
        # File references first, so an entry reference finds the file its field names.
        by_field: dict[str, Ref] = {}
        for decl in [d for d in decls if "entry_of" not in d]:
            for field, value in walk(f.data, decl["path"]):
                if not isinstance(value, str):
                    continue
                ref = _file_ref(f, field, decl["kind"], value, read_dirs, stores)
                by_field[field] = ref
                out.append(ref)
        for decl in [d for d in decls if "entry_of" in d]:
            holder = by_field.get(decl["entry_of"])
            for field, value in walk(f.data, decl["path"]):
                if isinstance(value, str):
                    out.append(_entry_ref(f, field, decl["kind"], value, holder, stores))
    return out


def _file_ref(
    f: LabFile, field: str, kind: str, value: str, read_dirs: Sequence[Path], stores: _Stores
) -> Ref:
    loc = locate(kind, value, read_dirs)
    state, reason = loc.state, loc.reason
    if state == "missing":
        reason = f"`{field}` names {kind} `{value}`, which does not exist"
    elif state == "present" and kind == "credentials" and loc.path is not None:
        state, error = store_state(loc.path, stores)
        if error is not None:
            reason = f"credential store `{value}` {error}"
    elif reason is not None:
        reason = f"{kind} `{value}` {reason}"
    edge = Edge(
        from_path=f.rel, field=field, to_path=loc.rel, to_entry=None, resolved=state == "present"
    )
    return Ref(edge, kind, value, state, reason, entry=False, target=loc.path)


def _entry_ref(
    f: LabFile, field: str, kind: str, label: str, holder: Ref | None, stores: _Stores
) -> Ref:
    if holder is None or holder.state != "present":
        to_path = holder.edge.to_path if holder is not None else None
        why = "names no store" if holder is None else f"store `{holder.value}` is {holder.state}"
        edge = Edge(from_path=f.rel, field=field, to_path=to_path, to_entry=label, resolved=False)
        return Ref(edge, kind, label, "missing", f"login `{label}`: the file {why}", entry=True)
    assert holder.target is not None  # a present reference resolved to a file
    names, _error = stores.entries(holder.target)
    found = names is not None and label in names
    reason = None if found else f"login `{label}` is not in store `{holder.value}`"
    edge = Edge(
        from_path=f.rel, field=field, to_path=holder.edge.to_path, to_entry=label, resolved=found
    )
    return Ref(
        edge,
        kind,
        label,
        "present" if found else "broken",
        reason,
        entry=True,
        target=holder.target,
    )
