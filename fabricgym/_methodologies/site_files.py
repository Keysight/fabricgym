"""The files a site's ``plugins.<name>`` block names: an entry-point contract.

A site file's ``plugins`` mapping holds one block per plugin, read at run time
through ``Target.plugin_settings``. A block often names other files (a config,
a topology the config names). A plugin says which, and how its block is
shaped, by publishing a callable in ``SITE_FILES_GROUP`` under the block's
key. Core defines the contract; a tool that shows or edits sites calls it.

Design: ``docs/site/contributing/design/methodologies.md#site-files``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Final

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

SITE_FILES_GROUP: Final = "fabricgym.site_files"
"""The entry-point group a plugin publishes its site-files callable in.

The entry point's name is the site's ``plugins.<name>`` key. Its value is a
callable ``(site_path: str, block: dict) -> dict``: the site file's absolute
path and the parsed block in, a reply matching [SITE_FILES_SCHEMA][] out. The
callable imports nothing from the caller and never raises for user input.

Since: v1.0.0
"""

_NULLABLE_OBJECT = {"type": ["object", "null"]}

SITE_FILES_SCHEMA: Final[dict[str, Any]] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["format", "files", "block_schema"],
    "properties": {
        "format": {"const": 1},
        "files": {
            "type": "array",
            "maxItems": 100,
            "items": {
                "type": "object",
                "required": ["path", "kind", "label", "origin", "schema"],
                "properties": {
                    "path": {"type": "string", "minLength": 1},
                    "kind": {"type": "string", "minLength": 1},
                    "label": {"type": "string"},
                    "origin": {"enum": ["authored", "generated"]},
                    "schema": _NULLABLE_OBJECT,
                },
            },
        },
        "block_schema": _NULLABLE_OBJECT,
    },
}
"""The JSON Schema a [SITE_FILES_GROUP][] reply matches (format 1).

``files`` lists each file the block names, at most 100: an absolute ``path``
(whether or not the file exists), a ``kind`` of ``<name>-<id>``, a ``label``,
an ``origin`` of ``authored`` or ``generated``, and a JSON Schema for the
file or ``null``. ``block_schema`` is a JSON Schema for the block itself, or
``null``. Keys the schema does not name are allowed and ignored.
[site_files_problem][] also checks what a schema cannot say.

Since: v1.0.0
"""

_VALIDATOR = Draft202012Validator(SITE_FILES_SCHEMA)


def site_files_problem(reply: object, name: str) -> str | None:
    """Why ``reply`` from plugin ``name`` breaks the site-files contract, or ``None``.

    Checks [SITE_FILES_SCHEMA][], then what it cannot say: every path is
    absolute and resolvable, every kind is ``<name>-<id>`` with a non-empty
    id, and every schema is itself a valid JSON Schema.

    Args:
        reply: What the plugin's [SITE_FILES_GROUP][] callable returned.
        name: The entry point's name, the site's ``plugins.<name>`` key.

    Returns:
        The first problem found, or ``None`` when the reply is valid.

    Example:
        ```python
        from fabricgym.methodologies import site_files_problem

        reply = {"format": 1, "files": [], "block_schema": None}
        assert site_files_problem(reply, "acme") is None
        assert site_files_problem({"format": 2}, "acme") is not None
        ```

    Since: v1.0.0
    """
    errors = sorted(_VALIDATOR.iter_errors(reply), key=lambda e: list(map(str, e.path)))
    if errors:
        where = "/".join(str(p) for p in errors[0].path) or "reply"
        return f"{where}: {errors[0].message}"
    assert isinstance(reply, dict)  # the schema guarantees it
    prefix = f"{name}-"
    for item in reply["files"]:
        if not Path(item["path"]).is_absolute():
            return f"path {item['path']!r} is not absolute"
        try:
            os.path.realpath(item["path"])
        except (OSError, ValueError) as exc:
            return f"path {item['path']!r} cannot be resolved ({exc})"
        if not item["kind"].startswith(prefix) or len(item["kind"]) == len(prefix):
            return f"kind {item['kind']!r} is not {prefix}<id>"
    for schema in [item["schema"] for item in reply["files"]] + [reply["block_schema"]]:
        if schema is None:
            continue
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            return f"a schema is not a valid JSON Schema ({exc.message})"
    return None
