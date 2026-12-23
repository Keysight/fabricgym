"""The installation tracking file (docs/site/contributing/design/installation.md#model).

``<bootstrap dir>/fabricgym.yaml`` records where the workspace is and which
versions and files were set up. It holds no settings.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Final

import yaml
from pydantic import BaseModel, ValidationError

from fabricgym._config.installation.errors import InstallationError
from fabricgym._config.installation.locate import TRACKING_FILENAME

HEADER: Final = (
    "# FabricGym installation tracking. This file records where the workspace is\n"
    "# and which versions and files were set up. It is the only configuration in\n"
    "# this directory, and it is for setup and installation tracking only.\n"
    "# Every other setting goes in <workspace>/config/ (see fabricgym.local.yaml\n"
    "# there); `fabricgym setup verify` prints the path. Do not put settings here.\n"
)

_DEFAULT_MODE: Final = 0o644


class CoreRecord(BaseModel):
    """The fabricgym version that set up the workspace.

    ``fingerprint`` is the payload fingerprint recorded for an editable install.
    """

    version: str
    editable: bool = False
    fingerprint: str | None = None


class PluginRecord(BaseModel):
    """One plugin's setup state; ``pending`` marks a failed install to retry.

    ``files`` maps the plugin's workspace-relative paths to the hash recorded when copied,
    kept apart from core's so each component's refresh sees only its own files.
    """

    version: str
    editable: bool = False
    fingerprint: str | None = None
    initialized: bool = False
    pending: bool = False
    note: str | None = None
    files: dict[str, str] = {}


class InstallRecord(BaseModel):
    """Contents of ``<bootstrap dir>/fabricgym.yaml``.

    ``files`` maps core's workspace-relative paths to the hash recorded when copied; each
    plugin's are in its own record.
    """

    workspace: str
    fabricgym: CoreRecord
    plugins: dict[str, PluginRecord] = {}
    files: dict[str, str] = {}


def read_record(bootstrap_dir: Path) -> InstallRecord:
    """Parse the tracking file; raise ``InstallationError`` if it is unusable."""
    path = bootstrap_dir / TRACKING_FILENAME
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise InstallationError(f"Cannot read the installation file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise InstallationError(f"The installation file {path} is not a mapping.")
    if not data.get("workspace"):
        raise InstallationError(
            f"The workspace pointer in {path} is empty ({data.get('workspace')!r}); "
            "set it to the workspace directory."
        )
    try:
        return InstallRecord.model_validate(data)
    except ValidationError as exc:
        raise InstallationError(f"The installation file {path} is invalid: {exc}") from exc


def write_record(bootstrap_dir: Path, record: InstallRecord) -> None:
    """Write the header then the record, via temp file and rename; keep the mode."""
    path = bootstrap_dir / TRACKING_FILENAME
    body = yaml.safe_dump(record.model_dump(), sort_keys=False)
    try:
        mode = path.stat().st_mode & 0o777
    except FileNotFoundError:
        mode = _DEFAULT_MODE
    fd, tmp = tempfile.mkstemp(dir=bootstrap_dir, prefix=f".{TRACKING_FILENAME}.")
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(HEADER + body)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def encode_workspace(bootstrap_dir: Path, workspace: Path, *, home: Path | None = None) -> str:
    """The pointer to store (D18).

    Relative when the workspace is at or below the directory holding
    ``.fabricgym``, except for the home bootstrap directory (a system install),
    which is always absolute.
    """
    bootstrap = bootstrap_dir.resolve()
    target = workspace.resolve()
    if bootstrap == ((Path.home() if home is None else home) / ".fabricgym").resolve():
        return str(target)
    parent = bootstrap.parent
    if target == parent or parent in target.parents:
        return os.path.relpath(target, parent)
    return str(target)


def workspace_path(bootstrap_dir: Path, record: InstallRecord) -> Path:
    """Resolve the pointer; relative ones start at the directory holding ``.fabricgym``."""
    path = bootstrap_dir / TRACKING_FILENAME
    try:
        pointer = Path(record.workspace).expanduser()
    except RuntimeError as exc:
        raise InstallationError(
            f"The workspace pointer {record.workspace!r} in {path} cannot be expanded: {exc}"
        ) from exc
    target = (bootstrap_dir.resolve().parent / pointer).resolve()
    if not target.is_dir():
        raise InstallationError(
            f"The workspace pointer {record.workspace!r} in {path} names no directory ({target})."
        )
    return target
