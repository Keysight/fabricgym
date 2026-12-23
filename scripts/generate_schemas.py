#!/usr/bin/env python3
"""Generate JSON Schema files from Pydantic models.

Run: python scripts/generate_schemas.py
Output: fabric/schemas/*.json, config/schemas/*.json and fabricgym-schema.json
"""

import copy
import json
import sys
import tomllib
from pathlib import Path
from typing import Final

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))

# CONFIG_SCHEMAS (editable config file -> its schema) is defined with the
# description, which carries it to calling tools; tests read it from here.
from fabricgym._cli._installation_description import (  # noqa: E402
    CONFIG_SCHEMAS,  # noqa: F401
    DESCRIPTION_FILE,
    describe,
)
from fabricgym._config.settings import FabricGymSettings  # noqa: E402
from fabricgym._domain.fabric.binding import RoleBinding  # noqa: E402
from fabricgym._domain.fabric.bound import BoundTopology  # noqa: E402
from fabricgym._domain.fabric.credentials import (  # noqa: E402
    CREDENTIAL_MODELS,
)
from fabricgym._domain.fabric.deployed import DeployedTopology  # noqa: E402
from fabricgym._domain.fabric.discovered import SiteDiscovered  # noqa: E402
from fabricgym._domain.fabric.inventory import PhysicalInventory  # noqa: E402
from fabricgym._domain.fabric.platform import PlatformMapping  # noqa: E402
from fabricgym._domain.fabric.profile import DeviceProfile  # noqa: E402
from fabricgym._domain.fabric.site import SiteSpec  # noqa: E402
from fabricgym._domain.fabric.spec import FabricSpec  # noqa: E402
from fabricgym._infrastructure.telemetry.port_forward_models import (  # noqa: E402
    PortForwardConfig,
)
from fabricgym._utils.schema import strip_since  # noqa: E402
from fabricgym._validation.topology_lint import SCHEMA_FILES  # noqa: E402

SCHEMAS_DIR = repo_root / "fabric" / "schemas"
CONFIG_SCHEMAS_DIR = repo_root / "config" / "schemas"

# Schema filename -> Pydantic model, for the config/ files that have one.
_CONFIG_MODEL_MAP: dict[str, type] = {
    "fabricgym.json": FabricGymSettings,
    "port_forward.json": PortForwardConfig,
}

# config/labs.yaml has no model: `read_lab_dirs` parses it by hand, so the
# schema is hand-written from that function's rules.
LABS_SCHEMA: Final[dict] = {
    "title": "LabDirs",
    "description": (
        "The lab repositories FabricGym searches besides its own fabric/ library. "
        "Each entry under `lab_dirs` is a lab root; its fabric/ directory is implied."
    ),
    "type": "object",
    "properties": {
        "lab_dirs": {
            "type": "array",
            "description": (
                "Lab repository roots, not their fabric/ subdirectories. A relative entry "
                "resolves against the workspace and `~` expands to the home directory. "
                "Every root must contain a fabric/ directory. Entries must not repeat, "
                "and no root may contain another or the workspace."
            ),
            "items": {
                "type": "string",
                "minLength": 1,
                "pattern": "\\S",
                "description": "Path to a lab root, e.g. `~/labs/lab1` or `../lab2`. Not blank.",
            },
        },
    },
    "additionalProperties": False,
}

# Map schema filename → Pydantic model (or custom schema dict)
_MODEL_MAP: dict[str, type] = {
    "profile.json": DeviceProfile,
    "binding.json": RoleBinding,
    "platform.json": PlatformMapping,
    "bound_topology.json": BoundTopology,
    "deployed_topology.json": DeployedTopology,
    "physical_inventory.json": PhysicalInventory,
    "site.json": SiteSpec,
    "site_discovered.json": SiteDiscovered,
    "fabric.json": FabricSpec,
}


def _allow_empty_file(schema: dict) -> None:
    """Let a config schema accept an empty or comment-only file.

    Such a file parses to None, and every loader treats it as all defaults."""
    schema["type"] = [schema["type"], "null"]
    note = "An empty file means all defaults."
    schema["description"] = (
        f"{schema['description']}\n\n{note}" if schema.get("description") else note
    )


def check_schema_lists_agree() -> None:
    """Stop when lint's SCHEMA_FILES and this script's _MODEL_MAP name different files.

    A file lint validates against but this script never writes is a stale or
    missing schema, and one written here but unknown to lint is never checked;
    either way the generated tree is wrong, so the run stops rather than warns.
    """
    expected_files = {Path(v).name for v in SCHEMA_FILES.values()}
    model_files = set(_MODEL_MAP.keys()) | {"credentials.json"}
    if expected_files != model_files:
        raise SystemExit(
            "SCHEMA_FILES (fabricgym/_validation/topology_lint.py) and _MODEL_MAP "
            "(scripts/generate_schemas.py) name different schema files: only in "
            f"SCHEMA_FILES {sorted(expected_files - model_files)}, only in _MODEL_MAP "
            f"{sorted(model_files - expected_files)}"
        )


def generate():
    SCHEMAS_DIR.mkdir(exist_ok=True)
    check_schema_lists_agree()

    schemas: dict[str, dict] = {}
    for filename, model_cls in _MODEL_MAP.items():
        schemas[filename] = model_cls.model_json_schema()

    # Credentials needs a custom schema (not a single Pydantic model). It
    # keeps the shape of the generated ones -- title, description, models
    # in $defs -- so the docs site renders it like every other file page.
    credential_models = CREDENTIAL_MODELS
    schemas["credentials.json"] = {
        "title": "CredentialStore",
        "description": (
            "Named logins and gNMI client certificates for physical devices. Each entry "
            "under `credentials:` is one credential, and its `method` chooses which kind; "
            "site files, inventory hosts and gNMI settings refer to entries by name."
        ),
        "type": "object",
        "properties": {
            "file_kind": {
                "const": "credentials",
                "description": "File-type marker for YAML tooling; always 'credentials'.",
                "type": "string",
            },
            "credentials": {
                # Null is `credentials:` with nothing under it: an empty store, as
                # `credentials init` writes one. The entries stay on this node (not in an
                # anyOf), so YAML editors still complete them.
                "type": ["object", "null"],
                "description": (
                    "Credentials by name. `method` picks the entry's kind. Nothing under "
                    "`credentials:` is an empty store."
                ),
                "additionalProperties": {
                    "oneOf": [{"$ref": f"#/$defs/{m.__name__}"} for m in credential_models]
                },
            },
        },
        "required": ["credentials"],
        "$defs": {m.__name__: m.model_json_schema() for m in credential_models},
    }
    # `method` is a plain str on the models, so every entry would match more
    # than one branch and fail the oneOf; its default is the one value each
    # kind accepts. It is required too: the loader (CredentialStore.from_dict)
    # refuses an entry without it, and without it an entry with only a
    # `username` matched the ssh_agent branch.
    for definition in schemas["credentials.json"]["$defs"].values():
        method = definition["properties"]["method"]
        method["const"] = method["default"]
        definition["required"] = [
            "method",
            *(r for r in definition.get("required", []) if r != "method"),
        ]

    for filename, schema in schemas.items():
        path = SCHEMAS_DIR / filename
        path.write_text(json.dumps(strip_since(schema), indent=2) + "\n")
        print(f"  wrote {path}")

    print(f"Generated {len(schemas)} schemas in {SCHEMAS_DIR}/")

    config_schemas: dict[str, dict] = {
        filename: model_cls.model_json_schema(by_alias=True)
        for filename, model_cls in _CONFIG_MODEL_MAP.items()
    }
    # A copy: `_allow_empty_file` edits in place, and LABS_SCHEMA is shared.
    config_schemas["labs.json"] = copy.deepcopy(LABS_SCHEMA)
    for schema in config_schemas.values():
        _allow_empty_file(schema)
    CONFIG_SCHEMAS_DIR.mkdir(exist_ok=True)
    for filename, schema in config_schemas.items():
        path = CONFIG_SCHEMAS_DIR / filename
        path.write_text(json.dumps(strip_since(schema), indent=2) + "\n")
        print(f"  wrote {path}")
    print(f"Generated {len(config_schemas)} schemas in {CONFIG_SCHEMAS_DIR}/")

    # Last: the description lists the shipped files, schemas included.
    version = tomllib.loads((repo_root / "pyproject.toml").read_text())["project"]["version"]
    path = repo_root / DESCRIPTION_FILE
    path.write_text(json.dumps(describe(version), indent=2) + "\n")
    print(f"  wrote {path}")


if __name__ == "__main__":
    generate()
