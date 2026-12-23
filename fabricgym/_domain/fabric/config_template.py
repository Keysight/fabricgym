"""Config templates for routing daemons and other node services.

A config template file uses YAML frontmatter separated from the body by
``---``.  The frontmatter carries metadata (name, file_kind, where to write
the config, how to start the service) while the body is the raw config text
with ``{variable}`` placeholders resolved at deploy time.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

import yaml
from pydantic import BaseModel


class ExpansionBlock(BaseModel):
    """A repeatable section expanded once per item in a collection.

    ``over`` names the iteration source:
      - ``"fabric_peers"`` — built-in, iterates over fabric-facing neighbors
      - ``"interfaces"``   — built-in, iterates over the node's addressed interfaces
      - anything else     — looked up in ``constants`` (must be a list of dicts)

    ``template`` is a list of format strings resolved per item.
    The joined result is available as ``{name}`` in the template body.
    """

    over: str
    template: list[str]


class ConfigTemplate(BaseModel):
    """Parsed config template with frontmatter metadata and body text."""

    file_kind: str = "config_template"
    name: str
    config_path: str | None = None  # Where to write on the target node, e.g. /etc/bird.conf
    start_command: str | None = None  # Command to run after writing, e.g. "bird"
    config_method: str = "file"  # "file" (write + start) or "inline" (embed in startup-config)
    expand: dict[str, ExpansionBlock] = {}
    constants: dict[str, int | str | list[dict[str, int | str]]] = {}
    body: str  # The config file template text (after the --- separator)

    @classmethod
    def load(cls, path: Path) -> ConfigTemplate:
        """Load a config template from a frontmatter file."""
        text = path.read_text()
        parts = text.split("---", 2)
        if len(parts) < 3:
            raise ValueError(
                f"{path}: config template must have YAML frontmatter between --- markers"
            )
        # parts[0] is before first ---, parts[1] is frontmatter, parts[2] is body
        frontmatter = yaml.safe_load(parts[1])
        if not isinstance(frontmatter, dict):
            raise ValueError(f"{path}: frontmatter must be a YAML mapping")
        body = parts[2].strip()
        return cls(body=body, **frontmatter)

    @classmethod
    def load_by_name(cls, name: str, read_dirs: Iterable[Path] | None = None) -> ConfigTemplate:
        """Load a config template by name (filename-keyed: <dir>/configs/<name>.conf.tmpl).

        read_dirs are fabric roots; None defaults to every hierarchy of the
        installation (its library and lab dirs). A name present in
        more than one root raises; absent raises FileNotFoundError.
        """
        from fabricgym._config.fabric_paths import load_fabric_paths, resolve_named

        dirs = (
            read_dirs
            if isinstance(read_dirs, list)
            else (list(read_dirs) if read_dirs is not None else load_fabric_paths().fabric_dirs())
        )
        path = resolve_named("configs", name, dirs, suffix=".conf.tmpl")
        return cls.load(path)
