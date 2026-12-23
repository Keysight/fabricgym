"""Render a field-level reference for the fabric config files.

Reads the JSON schemas in fabric/schemas/ (fabric.json, site.json,
site_discovered.json, profile.json, platform.json) -- the schemas are the
contract, not the Pydantic models -- and renders every field: type, default,
and the authoring description. The docs site's configuration pages are built
from render_schema_section; render_fabric_files renders every schema as one
page, which the unit suite checks for missing descriptions.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .md import cell

repo_root = Path(__file__).resolve().parents[2]
SCHEMAS_DIR = repo_root / "fabric" / "schemas"

# (schema filename, section label, example path) in the order they appear
# in the generated doc.
SCHEMA_SOURCES: list[tuple[str, str, str]] = [
    ("fabric.json", "Fabric spec", "<name>.yaml"),
    ("site.json", "Site file", "sites/<name>.yaml"),
    ("site_discovered.json", "Discovered site facts", "sites/<name>.discovered.yaml"),
    ("profile.json", "Device profile", "profiles/<name>.yaml"),
    ("platform.json", "Platform definition", "platforms/<name>.yaml"),
]

_TYPE_NAMES = {
    "string": "str",
    "integer": "int",
    "number": "float",
    "boolean": "bool",
}


def _slug(name: str) -> str:
    """Anchor slug for a heading, GitHub-markdown style."""
    s = name.lower()
    s = re.sub(r"[^a-z0-9- ]", "", s)
    return s.replace(" ", "-")


def _is_enum_def(node: dict[str, Any]) -> bool:
    """True for a pure value-vocabulary $defs entry (no properties of its own)."""
    return "enum" in node and "properties" not in node


def _render_enum_values(values: list[Any]) -> str:
    parts = [f'`"{v}"`' if isinstance(v, str) else f"`{v}`" for v in values]
    return " \\| ".join(parts)


def render_type(node: dict[str, Any], defs: dict[str, Any]) -> str:
    """Render a JSON-schema node as a readable type expression.

    $refs to object $defs become links to the generated subsection; $refs to
    pure-enum $defs (e.g. GnmiTlsMode) are inlined as their literal values.
    """
    if "$ref" in node:
        ref_name = node["$ref"].rsplit("/", 1)[-1]
        ref_node = defs.get(ref_name, {})
        if _is_enum_def(ref_node):
            return _render_enum_values(ref_node["enum"])
        return f"[{ref_name}](#{_slug(ref_name)})"

    if "enum" in node:
        return _render_enum_values(node["enum"])

    if "anyOf" in node or "oneOf" in node:
        parts: list[str] = []
        for sub in node.get("anyOf", node.get("oneOf")):
            if sub.get("type") == "null":
                continue
            rendered = render_type(sub, defs)
            if rendered not in parts:
                parts.append(rendered)
        return " \\| ".join(parts) if parts else "null"

    if "prefixItems" in node:
        items = ", ".join(render_type(i, defs) for i in node["prefixItems"])
        return f"tuple[{items}]"

    node_type = node.get("type")
    if isinstance(node_type, list):
        # A type list is a union written on one node (the credentials store
        # allows null this way so editors still complete its entries). Like
        # anyOf, null is dropped; each member keeps the node's other keys.
        members: list[str] = []
        for t in node_type:
            if t == "null":
                continue
            rendered = render_type({**node, "type": t}, defs)
            if rendered not in members:
                members.append(rendered)
        return " \\| ".join(members) if members else "null"
    if node_type == "array":
        return f"list[{render_type(node.get('items', {}), defs)}]"
    if node_type == "object":
        additional = node.get("additionalProperties")
        if isinstance(additional, dict):
            return f"dict[str, {render_type(additional, defs)}]"
        return "dict[str, Any]"
    if node_type in _TYPE_NAMES:
        return _TYPE_NAMES[node_type]
    if node_type:
        return str(node_type)
    return "any"


_CROSS_REF = re.compile(r"\[([A-Za-z_][\w.]*)\]\[\]")


def _prose(text: str, defs: dict[str, Any]) -> str:
    """A model's docstring as page prose. A docstring cross-reference
    `[Name][]` links to Name's section when this page has one, and is
    plain code otherwise: a file page has no API reference to point into."""

    def resolve(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in defs and not _is_enum_def(defs[name]):
            return f"[{name}](#{_slug(name)})"
        return f"`{name}`"

    return _CROSS_REF.sub(resolve, text)


def _render_default(node: dict[str, Any]) -> str | None:
    if "default" not in node:
        return None
    value = node["default"]
    if value is None:
        return "`null`"
    if value == []:
        return "`[]`"
    if value == {}:
        return "`{}`"
    if isinstance(value, str):
        return f'`"{value}"`'
    return f"`{value}`"


def _field_rows(node: dict[str, Any], defs: dict[str, Any]) -> list[tuple[str, str, str, str]]:
    """Field rows for one object schema node: required fields first (in
    declaration order), then the rest (in declaration order)."""
    properties: dict[str, Any] = node.get("properties", {})
    required = set(node.get("required", []))
    ordered_names = [n for n in properties if n in required] + [
        n for n in properties if n not in required
    ]

    rows = []
    for name in ordered_names:
        prop = properties[name]
        type_str = render_type(prop, defs)
        if name in required:
            default_str = "*required*"
        else:
            default_str = _render_default(prop) or "—"
        description = cell(_prose(prop.get("description", ""), defs))
        rows.append((f"`{name}`", type_str, default_str, description))
    return rows


def _render_table(rows: list[tuple[str, str, str, str]]) -> list[str]:
    lines = ["| Field | Type | Default | Description |", "| --- | --- | --- | --- |"]
    for field, type_str, default_str, description in rows:
        lines.append(f"| {field} | {type_str} | {default_str} | {description} |")
    return lines


def _render_model_section(
    heading_level: str, title: str, node: dict[str, Any], defs: dict[str, Any]
) -> list[str]:
    lines = [f"{heading_level} {title}", ""]
    description = _prose(node.get("description", "").strip(), defs)
    if description:
        lines.append(description)
        lines.append("")
    lines.extend(_render_table(_field_rows(node, defs)))
    lines.append("")
    return lines


def render_schema_section(schema: dict[str, Any], label: str, example: str, level: int = 2) -> str:
    """One schema's section: heading, description, field table, one
    subsection per object $defs entry. ``level`` is the heading level of the
    section itself; its subsections sit one level below."""
    defs: dict[str, Any] = schema.get("$defs", {})
    title = schema.get("title", label)
    lines = [f"{'#' * level} {label} (`{title}`, `{example}`)", ""]
    description = _prose(schema.get("description", "").strip(), defs)
    if description:
        lines.append(description)
        lines.append("")
    lines.extend(_render_table(_field_rows(schema, defs)))
    lines.append("")

    # One subsection per $defs model, alphabetical for determinism. Pure-enum
    # defs (e.g. GnmiTlsMode) are inlined at the call site, not sectioned.
    for def_name in sorted(defs):
        def_node = defs[def_name]
        if _is_enum_def(def_node):
            continue
        lines.extend(_render_model_section("#" * (level + 1), def_name, def_node, defs))

    return "\n".join(lines)


def _render_schema_file(filename: str, label: str, example_path: str) -> list[str]:
    schema = json.loads((SCHEMAS_DIR / filename).read_text())
    return render_schema_section(schema, label, example_path).split("\n")


def render_fabric_files() -> str:
    lines = [
        "# Fabric config file reference",
        "",
        "Field-level reference for the fabric-layer config files, rendered from",
        "the JSON schemas in `fabric/schemas/`.",
        "",
    ]
    for filename, label, example_path in SCHEMA_SOURCES:
        lines.extend(_render_schema_file(filename, label, example_path))
    # Single trailing newline, no trailing blank lines.
    return "\n".join(lines).rstrip() + "\n"
