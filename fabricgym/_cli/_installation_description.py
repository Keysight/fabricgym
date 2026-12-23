"""The installation description: ``fabricgym-schema.json``, format 2.

Setup ships this file to the workspace root. It tells tools that drive FabricGym
where every configuration file lives, what each one is, and which command
makes or removes it, so they read it instead of guessing core's layout.
Format 2 is a contract those tools pin: a change to its shape is a new format.

It is built from the constants the code uses (the lab layout, the credential
models, the payload, the CLI's exit codes) by ``scripts/generate_schemas.py``,
and ``tests/unit/installation/test_description.py`` pins each claim to the code
(docs/site/contributing/design/installation.md#description).

It lives in the CLI layer because it describes CLI commands: each producer is
an argv of this package's Typer app.
"""

from __future__ import annotations

import copy
from typing import Any, Final

from fabricgym._cli._exit_codes import EXIT_NEEDS_ACCEPTANCE, EXIT_PLUGIN_NAMESPACE_CHANGED
from fabricgym._config.fabric_paths import CONFIG_FILENAME as LABS_FILE
from fabricgym._config.installation.payload import core_shipped_files, payload_source
from fabricgym._domain.fabric.credentials import secret_pointers
from fabricgym._domain.fabric.layout import (
    FABRIC_SUBDIR,
    KINDS,
    LAB_CREATE_DIRS,
    PART_PATTERN,
    FileKind,
)
from fabricgym._domain.fabric.site_logins import LOGIN_PATHS

FORMAT: Final = 2
DESCRIPTION_FILE: Final = "fabricgym-schema.json"

#: The closed set of ``choices`` sources besides ``files:<kind>`` (the labels of
#: that kind's files): what a tool lists for a field that takes one of a fixed or
#: discoverable set of values.
CHOICE_SOURCES: Final = frozenset(
    {
        "entries:credentials",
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

#: Each file under ``config/`` a tool may show, with the schema it is edited
#: against.
INSTALLATION_FILES: Final[tuple[dict[str, Any], ...]] = (
    {
        "id": "labs",
        "path": LABS_FILE,
        "schema": "config/schemas/labs.json",
        # The rules `read_lab_dirs` applies to each entry.
        "lab_list": {
            "key": "lab_dirs",
            "relative_to": "workspace",
            "expand_user": True,
            "requires_subdir": FABRIC_SUBDIR,
            "refuses": ["nesting", "duplicates"],
        },
    },
    {"id": "settings", "path": "config/fabricgym.yaml", "schema": "config/schemas/fabricgym.json"},
    {
        "id": "settings-local",
        "path": "config/fabricgym.local.yaml",
        "schema": "config/schemas/fabricgym.json",
    },
    {
        "id": "port-forward",
        "path": "config/port_forward.yaml",
        "schema": "config/schemas/port_forward.json",
    },
    {
        "id": "port-forward-local",
        "path": "config/port_forward.local.yaml",
        "schema": "config/schemas/port_forward.json",
    },
)

#: Editable config file -> the schema it is edited against.
CONFIG_SCHEMAS: Final[dict[str, str]] = {
    f["path"]: f["schema"] for f in INSTALLATION_FILES if f["schema"] is not None
}

_LAB = ["--lab-dir", "{lab}"]
_CREDENTIALS_REF: Final = [{"path": "credentials", "kind": "credentials"}]
_PROFILE_REFS: Final = [
    {"path": p, "kind": "profile"}
    for p in ("defaults/profile", "roles/*/profile", "nodes/*/profile")
]
_LOGIN_REFS: Final = [
    {"path": p, "kind": "credentials", "entry_of": "credentials"} for p in LOGIN_PATHS
]


#: Reference kinds a fixed source already lists, so they get no ``files:<kind>``
#: choice: ``platforms`` is the platform files (a ``files:platform`` would repeat
#: it and offer a Create for a kind with no scaffold).
_LISTED_BY_SOURCE: Final = frozenset({"platform"})


def _file_choices(references: list[dict[str, str]]) -> list[dict[str, str]]:
    """One choice per reference: the files of its kind, or the entries of the store.

    A reference whose kind a fixed source lists takes that source, declared beside it.
    """
    return [
        {
            "path": r["path"],
            "source": "entries:credentials" if "entry_of" in r else f"files:{r['kind']}",
        }
        for r in references
        if r["kind"] not in _LISTED_BY_SOURCE
    ]


# What each kind adds beyond its layout entry. Implicit placeholders
# ({fabric}, {site}, {label}, {lab}) need no `placeholders` entry; a list
# inside an argv is an optional group, dropped when a placeholder in it is unset.
# `references` name the fields that hold another file's label, by path (slash-separated,
# `*` for any key or list index); `entry_of` marks a login inside the store the named
# field's file holds. `choices` name where a tool gets the values a field takes.
# Build keeps the bound file's own name (a topology renamed in its file would
# otherwise snap back to the label on a rebuild); `preview` is the same command
# with --print, which writes nothing.
_BOUND_NAME: Final = {
    "from": "field",
    "kind": "bound-topology",
    "field": "name",
    "optional": True,
}
_BOUND_BUILD: Final[list[Any]] = [
    "fabric",
    "build",
    "{fabric}",
    "--site",
    "{site}",
    *_LAB,
    ["--name", "{name}"],
]

_EXTRA: Final[dict[str, dict[str, Any]]] = {
    "site-discovered": {
        "producer": {
            "argv": [
                "fabric", "discover", "{fabric}", "--site", "{site}", "--apply", *_LAB,
                ["--credentials", "{credentials}"],
            ],
            "effect": "reads-lab",
            "placeholders": {
                "credentials": {
                    "from": "field", "kind": "site", "field": "credentials", "optional": True,
                },
            },
        },
    },
    "site": {
        "references": [{"path": "where", "kind": "platform"}, *_CREDENTIALS_REF, *_LOGIN_REFS],
        "choices": [
            {"path": "where", "source": "platforms"},
            {"path": "inventory/chassis/kind", "source": "chassis-kinds"},
        ],
        "scaffold": {
            "argv": [
                "fabric", "init", "--site", "{site}", *_LAB,
                ["--where", "{where}"],
                ["--endpoints", "{endpoints}"],
            ],
            "effect": "local",
            "placeholders": {
                "where": {
                    "from": "user",
                    "label": "Platform",
                    "pattern": "^[a-z0-9-]+$",
                    "optional": True,
                },
                "endpoints": {
                    "from": "user",
                    "label": "Endpoints",
                    "pattern": "^[a-z0-9-]+$",
                    "optional": True,
                },
            },
        },
    },
    "credentials": {
        "choices": [{"path": "credentials/*/method", "source": "credential-methods"}],
        "scaffold": {"argv": ["credentials", "init", "{name}", *_LAB], "effect": "local"},
    },
    "profile": {"choices": [{"path": "kind", "source": "nos-kinds"}]},
    "fabric-spec": {
        "references": _PROFILE_REFS,
        "choices": [
            {"path": "topology", "source": "templates"},
            *({"path": p, "source": "nos"} for p in ("defaults/nos", "roles/*/nos", "nodes/*/nos")),
        ],
        "scaffold": {"argv": ["fabric", "init", "{fabric}", *_LAB], "effect": "local"},
    },
    "bound-topology": {
        "inputs": [
            {"kind": "fabric-spec", "by": "parts"},
            {"kind": "site", "by": "parts"},
            {"kind": "site-discovered", "by": "parts", "optional": True},
        ],
        "references": _CREDENTIALS_REF,
        "producer": {
            "argv": _BOUND_BUILD,
            "effect": "local",
            "placeholders": {"name": _BOUND_NAME},
        },
        "preview": {
            "argv": [*_BOUND_BUILD, "--print"],
            "effect": "local",
            "placeholders": {"name": _BOUND_NAME},
        },
        "staleness": {"argv": ["fabric", "build-status", *_LAB], "batch": True},
    },
    "deployed-topology": {
        "inputs": [
            {"kind": "bound-topology", "by": "parts"},
            {"kind": "bound-topology", "by": "hash", "field": "bound_source_hash"},
        ],
        "producer": {
            "argv": [
                "fabric", "deploy", "-t", "{label}", "-o", "{label}", *_LAB,
                ["--ssh-host", "{ssh_host}"],
            ],
            "effect": "changes-lab",
            "placeholders": {
                "ssh_host": {
                    "from": "user",
                    "label": "SSH host (platforms deployed to one host)",
                    "pattern": "^[A-Za-z0-9_.@:-]+$",
                    "optional": True,
                },
            },
            "needs_acceptance": {"exit_code": EXIT_NEEDS_ACCEPTANCE, "add_argv": ["--yes"]},
        },
        "staleness": {"by": "hash", "field": "bound_source_hash"},
        "teardown": {
            "argv": ["cleanup", "fabric", "-t", "{label}", *_LAB],
            "effect": "tears-down",
            "plan": ["cleanup", "fabric", "-t", "{label}", *_LAB, "--plan"],
        },
        # Marks the deployed file destroyed and touches nothing else, for a deploy cleanup
        # cannot remove; its plan is what is then left as it is (the teardown's steps less
        # its checks), or plan_error. `local`: it writes one file. --yes: the tool asks.
        "forget": {
            "argv": ["cleanup", "fabric", "-t", "{label}", "--forget", "--yes", *_LAB],
            "effect": "local",
            "plan": ["cleanup", "fabric", "-t", "{label}", "--forget", *_LAB, "--plan"],
        },
    },
}  # fmt: skip


#: Commands a tool runs that belong to no file kind. `{lab}` is the lab root, filled
#: as for a producer. `choices` prints every `choices` source's current values;
#: `status` prints where the lab stands (`fabricgym._application.lab_status`);
#: `init` starts a lab of the lab type `{type}` (writes its spec, and its site if needed);
#: `remove` deletes the spec or site `{path}` (relative to the lab's `fabric/`) that no pipeline uses.
_LAB_COMMANDS: Final[dict[str, dict[str, Any]]] = {
    "choices": {"argv": ["lab", "choices", *_LAB, "--json"], "effect": "local"},
    "status": {"argv": ["lab", "status", *_LAB, "--json"], "effect": "local"},
    "init": {"argv": ["lab", "init", "--type", "{type}", *_LAB], "effect": "local"},
    "remove": {"argv": ["lab", "remove", "{path}", *_LAB], "effect": "local"},
}


def file_choice_kinds() -> list[str]:
    """The file kinds some reference names: the description's ``files:<kind>`` sources."""
    return sorted(
        {
            c["source"].removeprefix("files:")
            for k in KINDS
            for c in _kind(k).get("choices", [])
            if c["source"].startswith("files:")
        }
    )


def described_kinds() -> dict[str, dict[str, Any]]:
    """Each kind's description entry (references, scaffold, producer...), by kind name.

    ``lab status`` reads its references and scaffolds from here, so it follows
    what the description tells other tools.
    """
    return {k.kind: _kind(k) for k in KINDS}


def _kind(kind: FileKind) -> dict[str, Any]:
    patterns = [
        {"path": p.template, **({"defaults": dict(p.defaults)} if p.defaults else {})}
        for p in kind.patterns
    ]
    secrets = secret_pointers() if kind.kind == "credentials" else []
    extra = copy.deepcopy(_EXTRA.get(kind.kind, {}))
    if "references" in extra:
        extra["choices"] = [*extra.get("choices", []), *_file_choices(extra["references"])]
    return {
        "kind": kind.kind,
        "origin": kind.origin,
        "shared": kind.shared,
        "schema": kind.schema,
        "patterns": patterns,
        **extra,
        "secrets": secrets,
    }


def describe(version: str) -> dict[str, Any]:
    """The installation description (format 2) for FabricGym ``version``."""
    # Tracked files only: an ignored build product must not reach the committed file.
    shipped = sorted(
        p for p in core_shipped_files(payload_source(), tracked_only=True) if p != DESCRIPTION_FILE
    )
    return {
        "format": FORMAT,
        "fabricgym_version": version,
        "part_pattern": PART_PATTERN,
        "resolution": {"unique_across": ["lab", "workspace"]},
        # Exit codes every command can return, as opposed to a producer's own
        # `needs_acceptance`.
        "exit_codes": {"plugin_namespace_changed": EXIT_PLUGIN_NAMESPACE_CHANGED},
        "lab_dir": {"fabric_subdir": FABRIC_SUBDIR, "create": list(LAB_CREATE_DIRS)},
        "installation_files": copy.deepcopy(list(INSTALLATION_FILES)),
        "lab_commands": copy.deepcopy(_LAB_COMMANDS),
        "kinds": [_kind(k) for k in KINDS],
        "shipped": shipped,
    }
