"""Find the bootstrap directory (docs/site/contributing/design/installation.md#discovery).

First match wins: ``--bootstrap-dir`` or ``FABRICGYM_BOOTSTRAP_DIR``, then
``.fabricgym`` in the current directory only (no ancestors), then
``~/.fabricgym`` (found by ``home`` also when run from ``~``). A directory is
an installation only when its ``fabricgym.yaml`` has a ``workspace:`` entry,
so a directory of old state files reads as "not set up".
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Final, Literal, NamedTuple

import yaml

from fabricgym._config.installation.errors import NoInstallationError

BOOTSTRAP_ENV: Final = "FABRICGYM_BOOTSTRAP_DIR"
BOOTSTRAP_DIRNAME: Final = ".fabricgym"
TRACKING_FILENAME: Final = "fabricgym.yaml"


class Located(NamedTuple):
    bootstrap_dir: Path
    rule: Literal["flag", "env", "cwd", "home"]


def is_installation(bootstrap_dir: Path) -> bool:
    """True when ``bootstrap_dir/fabricgym.yaml`` parses and has ``workspace:``."""
    try:
        data = yaml.safe_load((bootstrap_dir / TRACKING_FILENAME).read_text())
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return False
    return isinstance(data, dict) and "workspace" in data


def locate(
    *,
    flag: Path | None = None,
    cwd: Path | None = None,
    home: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> Located:
    """Return the bootstrap directory and the rule that found it.

    A flag or environment value that names no installation raises, naming
    that path; it never falls through to the later rules.
    """
    env = (os.environ if environ is None else environ).get(BOOTSTRAP_ENV)

    if flag is not None:
        return _explicit(Path(flag), "flag", "--bootstrap-dir")
    if env:
        return _explicit(Path(env), "env", BOOTSTRAP_ENV)

    here = (Path.cwd() if cwd is None else cwd) / BOOTSTRAP_DIRNAME
    there = (Path.home() if home is None else home) / BOOTSTRAP_DIRNAME
    # Run from ~, ./.fabricgym is the system install, found by "home". Compared as
    # spelled, normalised but with symlinks not resolved, like the rest of discovery.
    if is_installation(here) and os.path.normpath(here) != os.path.normpath(there):
        return Located(here, "cwd")
    if is_installation(there):
        return Located(there, "home")
    raise NoInstallationError()


def bootstrap_dir_from(value: str | os.PathLike[str], *, cwd: Path | None = None) -> Path:
    """The bootstrap directory a user's value names (workspace design, D28).

    A value whose last component is ``.fabricgym`` names that directory; any other
    value is the directory in which ``.fabricgym`` is created or looked for. ``~`` is
    expanded and a relative value is made absolute against ``cwd``; symlinks are not
    resolved.
    """
    path = Path(value).expanduser()  # the variable is often set with a quoted, unexpanded ~
    if not path.is_absolute():
        path = (Path.cwd() if cwd is None else cwd) / path
    return path if path.name == BOOTSTRAP_DIRNAME else path / BOOTSTRAP_DIRNAME


def _explicit(value: Path, rule: Literal["flag", "env"], source: str) -> Located:
    path = bootstrap_dir_from(value)
    if not is_installation(path):
        raise NoInstallationError(
            f"No FabricGym installation at {path} (from {source}).\nRun: fabricgym setup"
        )
    return Located(path, rule)
