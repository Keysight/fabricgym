"""Every choice source's current values, for tools that fill a lab's fields.

A field of a lab file takes one of a set of values (a platform, a NOS, a
profile, a credential entry...). The installation description names where each
field gets its values (``choices``); this module resolves those sources against
what is installed and in the lab right now, so a plugin installed after setup
appears without regenerating anything.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Final

import yaml

from fabricgym._application.fabric_defaults import EMULATOR_NOS, registered_emulator_nos
from fabricgym._application.lab_status.first_test import fits
from fabricgym._application.lab_types import deployer_of, recipe
from fabricgym._application.offered_shapes import offered_shapes
from fabricgym._config import fabric_paths
from fabricgym._config.fabric_paths import FabricPaths, Hierarchy
from fabricgym._domain.fabric.credentials import CREDENTIAL_MODELS
from fabricgym._domain.fabric.layout import FileKind, bound_label, kind_named
from fabricgym._domain.fabric.templates.registry import TemplateRegistry
from fabricgym._domain.workloads.registry import WorkloadRegistry
from fabricgym._infrastructure.fabric.nos_registry import NosRegistry
from fabricgym._utils.plugin_namespaces import CORE_PACKAGE

FORMAT: Final = 1

#: The fixed sources this module resolves, besides ``files:<kind>`` and the
#: credential entries.
SOURCES: Final = frozenset(
    {
        "nos",
        "nos-kinds",
        "chassis-kinds",
        "credential-methods",
        "platforms",
        "templates",
        "workloads",
        "shapes",
    }
)

_SHIPPED: Final = "shipped"


@dataclass(frozen=True)
class Choice:
    """One value a field may take, with where it came from.

    ``origin`` is ``"shipped"``, ``"lab"``, ``"workspace"`` or ``"plugin:<dist>"``.
    """

    value: str
    description: str
    origin: str


def _shipped_paths(workspace: Path) -> set[str]:
    """The workspace-relative files core ships: the installation description's list."""
    import json

    described = workspace / "fabricgym-schema.json"
    if described.is_file():
        return set(json.loads(described.read_text()).get("shipped", []))
    from fabricgym._config.installation.payload import core_shipped_files, payload_source

    return set(core_shipped_files(payload_source(), tracked_only=True))


def _dist_origin(dist: str | None) -> str:
    """``shipped`` for core's own distribution (or none), else ``plugin:<dist>``."""
    if dist is None or dist.lower().replace("_", "-") == CORE_PACKAGE:
        return _SHIPPED
    return f"plugin:{dist}"


def _rows(choices: Iterable[Choice]) -> list[dict[str, Any]]:
    return [asdict(c) for c in sorted(choices, key=lambda c: (c.value, c.origin))]


def _origin_of_file(
    rel: str, hierarchy: Hierarchy, shipped: set[str], plugin_files: dict[str, str]
) -> str:
    if not hierarchy.is_library:
        return "lab"
    if rel in plugin_files:
        return plugin_files[rel]
    return _SHIPPED if rel in shipped else "workspace"


def _label(kind: FileKind, parts: dict[str, str]) -> str:
    if "fabric" in parts and "site" in parts:
        return bound_label(parts["fabric"], parts["site"])
    return next(iter(parts.values()))


def _files(
    kind: FileKind,
    hierarchies: tuple[Hierarchy, ...],
    shipped: set[str],
    plugin_files: dict[str, str],
) -> list[Choice]:
    out: list[Choice] = []
    for h in hierarchies:
        for pattern in kind.patterns:
            glob = "*".join(part for part in re.split(r"\{\w+\}", pattern.template))
            for path in sorted(h.fabric_dir.glob(glob)):
                rel = path.relative_to(h.fabric_dir).as_posix()
                parts = pattern.match(rel)
                if parts is None or not path.is_file():
                    continue
                full = f"fabric/{rel}"
                out.append(
                    Choice(_label(kind, parts), "", _origin_of_file(full, h, shipped, plugin_files))
                )
    return out


def _credential_entries(hierarchies: tuple[Hierarchy, ...]) -> dict[str, list[dict[str, Any]]]:
    """Entry names (never values) of each credential store; the method is the description."""
    kind = kind_named("credentials")
    stores: dict[str, list[Choice]] = {}
    for h in hierarchies:
        for pattern in kind.patterns:
            for path in sorted(h.fabric_dir.glob(pattern.template.replace("{name}", "*"))):
                parts = pattern.match(path.relative_to(h.fabric_dir).as_posix())
                if parts is None:
                    continue
                try:
                    data = yaml.safe_load(path.read_text())
                    entries = data["credentials"] if isinstance(data, dict) else {}
                    if not isinstance(entries, dict):
                        entries = {}
                except Exception:
                    entries = {}  # a store that does not load lists no entries
                origin = "lab" if not h.is_library else "workspace"
                stores.setdefault(parts["name"], []).extend(
                    Choice(
                        str(name),
                        str(entry.get("method", "")) if isinstance(entry, dict) else "",
                        origin,
                    )
                    for name, entry in entries.items()
                )
    return {name: _rows(choices) for name, choices in sorted(stores.items())}


def _plugin_files(nos: NosRegistry) -> dict[str, str]:
    """Workspace path -> origin, for the files installed NOS plugins ship."""
    out: dict[str, str] = {}
    for defn in nos.definitions():
        if defn.shipped_files is None or nos.is_core(defn):
            continue
        origin = _dist_origin(nos.distribution_of(defn))
        out.update(dict.fromkeys(defn.shipped_files(), origin))
    return out


def resolve_choices(
    lab_dir: Path, *, file_kinds: Iterable[str] = ("profile", "credentials")
) -> dict[str, Any]:
    """Every choice source's current values for the lab at ``lab_dir``.

    ``file_kinds`` are the kinds whose files some reference names (the
    description's ``files:<kind>`` sources). Returns ``{"format": 1, "sources":
    {name: [Choice dict]}, "entries": {"credentials": {store: [Choice dict]}}}``,
    every list sorted by value except ``shapes``, which is sorted by rank. Credential entries are names only. A ``shapes``
    row also names the installed ``workloads`` that fit it, by the rule
    ``lab status`` uses.

    Raises:
        LabDirError: ``lab_dir`` is not a configured lab (or the workspace root).
    """
    paths: FabricPaths = fabric_paths.load_fabric_paths()
    target = paths.write_target_without_input(lab_dir)
    hierarchies = (target,) if target.is_library else (target, paths.library)
    shipped = _shipped_paths(paths.library.root)

    nos_registry = NosRegistry()
    nos_registry.discover_plugins()
    templates = TemplateRegistry()
    templates.discover_plugins()
    workloads = WorkloadRegistry()
    workloads.discover_plugins()
    plugin_files = _plugin_files(nos_registry)

    # A profile's `kind` is a device kind; a spec's `nos` is a NOS name or alias
    # (what `kind_for_nos_name` resolves): `ixos` is a kind, `keysight-aresone` its name.
    nos_kinds: list[Choice] = []
    nos: list[Choice] = []
    for defn in nos_registry.definitions():
        origin = _dist_origin(nos_registry.distribution_of(defn))
        nos_kinds.extend(Choice(k, defn.qualified_name, origin) for k in defn.kinds)
        nos.extend(Choice(t, defn.qualified_name, origin) for t in defn.nos_tokens)

    platforms = _files(kind_named("platform"), hierarchies, shipped, plugin_files)
    chassis = [
        Choice(token, defn.qualified_name, _dist_origin(nos_registry.distribution_of(defn)))
        for defn in nos_registry.definitions()
        for token in sorted(defn.nos_tokens & EMULATOR_NOS)
    ]
    sources: dict[str, list[dict[str, Any]]] = {
        "nos": _rows(nos),
        "nos-kinds": _rows(nos_kinds),
        "chassis-kinds": _rows(chassis),
        # A credential entry's `method`: core's credential kinds, each with the first line of
        # its model's description.
        "credential-methods": _rows(
            Choice(
                str(m.model_fields["method"].default),
                (m.__doc__ or "").strip().splitlines()[0],
                _SHIPPED,
            )
            for m in CREDENTIAL_MODELS
        ),
        "platforms": _rows(platforms),
        "templates": _rows(
            Choice(cli, d.description, _dist_origin(templates.distribution_of(d.qualified_name)))
            for cli, d in templates.cli_names().items()
        ),
        "workloads": _rows(
            Choice(cli, d.description, _dist_origin(workloads.distribution_of(d.qualified_name)))
            for cli, d in workloads.cli_names().items()
        ),
    }
    emulators = registered_emulator_nos(nos_registry)
    read_dirs = list(paths.scoped_read_dirs(target))
    workload_defs = workloads.all()
    shape_rows = []
    for s in offered_shapes(read_dirs, nos_registry):
        row = asdict(Choice(s.id, s.words, _SHIPPED))
        row.update(
            platform=s.platform,
            endpoints=s.endpoints,
            words=s.words,
            scaffold=list(s.scaffold),
            # Offered whether or not anything fits: a lab may be shaped before its plugin is in.
            workloads=sorted(
                d.qualified_name
                for d in workloads.all()
                if fits(d, s.endpoints, s.platform, emulators)
            ),
        )
        card = recipe(s, deployer_of(s.platform, read_dirs), workload_defs, emulators)
        row.update(
            title=s.title,
            blurb=s.blurb,
            recommended=s.recommended,
            featured=s.featured,
            rank=s.rank,
            creates=list(card.creates),
            fill_in=list(card.fill_in),
            first_tests=[
                {"workload": t.workload, "needs": list(t.needs)} for t in card.first_tests
            ],
        )
        shape_rows.append(row)
    sources["shapes"] = sorted(shape_rows, key=lambda r: r["rank"])
    for kind in file_kinds:
        sources[f"files:{kind}"] = _rows(
            _files(kind_named(kind), hierarchies, shipped, plugin_files)
        )
    return {
        "format": FORMAT,
        "sources": dict(sorted(sources.items())),
        "entries": {"credentials": _credential_entries(hierarchies)},
    }


__all__ = ["Choice", "SOURCES", "resolve_choices"]
