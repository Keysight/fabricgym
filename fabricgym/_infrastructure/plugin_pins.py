"""The namespace each plugin package declared when FabricGym first saw it.

A package's namespace is recorded on first sight in ``plugin-namespaces.json`` in
the bootstrap directory. A later change, in either direction (the package now
declares another namespace, or a namespace recorded for one package is declared
by another), stops the program until the user accepts it with
``fabricgym plugins accept``. Records of uninstalled packages are kept, so a
reinstall with another namespace is still caught.

This check runs only at program start (CLI, Studio, ``run_trials``); discovery
and ``namespace_table()`` never call it and never write pin state.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Final

from packaging.utils import canonicalize_name

from fabricgym._config.installation.api import current
from fabricgym._config.installation.errors import NoInstallationError
from fabricgym._utils.plugin_namespaces import namespace_table

PIN_FILE: Final = "plugin-namespaces.json"
_VERSION: Final = 1

_ACCEPT_LINES: Final = (
    "changes what it may register. If you expect this change:\n"
    "    fabricgym plugins accept {package}"
)


class PluginNamespaceChanged(Exception):
    """A plugin package's namespace differs from the one recorded when it was first seen.

    ``str()`` is the full message, ending with the command that accepts the change.

    Since: v1.0.0
    """


class PinRecordError(Exception):
    """The pin record is unreadable or malformed; the message names the file.

    The file is never overwritten: re-pinning silently would defeat the check.

    Since: v1.0.0
    """


def _read(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        packages = data["packages"]
        if (
            data.get("version") != _VERSION
            or not isinstance(packages, dict)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in packages.items())
        ):
            raise ValueError("unexpected shape")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise PinRecordError(
            f"error: the plugin namespace record {path} is unreadable or malformed ({exc}). "
            "Fix or remove the file; it is not overwritten."
        ) from exc
    return dict(packages)


def _write(path: Path, packages: Mapping[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{PIN_FILE}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(
                {"version": _VERSION, "packages": dict(sorted(packages.items()))}, handle, indent=2
            )
            handle.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _canonical(declared: Mapping[str, str]) -> dict[str, str]:
    return {canonicalize_name(package): namespace for package, namespace in declared.items()}


def check_pins(declared: Mapping[str, str], path: Path) -> None:
    """Compare ``declared`` (package to namespace) with the record at ``path``.

    Raises ``PluginNamespaceChanged`` for the first mismatch in either direction,
    checked over every record (uninstalled packages' included) before anything is
    written. Otherwise records packages not seen before, writing only if there are any.
    Never removes a record.
    """
    recorded = _read(path)
    now = _canonical(declared)
    owners = {namespace: package for package, namespace in recorded.items()}
    for package, namespace in now.items():
        old = recorded.get(package)
        if old is not None and old != namespace:
            raise PluginNamespaceChanged(
                f"error: {package} now declares namespace {namespace!r}; it declared {old!r}\n"
                "when FabricGym first saw it. A plugin update that changes its namespace\n"
                + _ACCEPT_LINES.format(package=package)
            )
        holder = owners.get(namespace)
        if old is None and holder is not None and holder != package:
            raise PluginNamespaceChanged(
                f"error: {package} declares namespace {namespace!r}, which FabricGym first "
                f"saw declared by {holder}.\n"
                "A plugin update that changes its namespace changes what it may register.\n"
                "If you expect this change:\n"
                f"    fabricgym plugins accept {package}"
            )
    new = {package: ns for package, ns in now.items() if package not in recorded}
    if new:
        _write(path, {**recorded, **new})


def accept(package: str, declared: Mapping[str, str], path: Path) -> None:
    """Record ``package``'s currently declared namespace as its pin.

    Any other package's record holding that same namespace is dropped, so the
    namespace-changing-hands case is accepted too. A package not in ``declared``
    raises ``ValueError``.
    """
    now = _canonical(declared)
    key = canonicalize_name(package)
    if key not in now:
        raise ValueError(f"{package!r} declares no namespace; there is nothing to accept")
    recorded = _read(path)
    namespace = now[key]
    kept = {p: ns for p, ns in recorded.items() if ns != namespace or p == key}
    kept[key] = namespace
    _write(path, kept)


def forget(package: str, path: Path) -> bool:
    """Remove ``package``'s record; True if there was one (forgetting none is a no-op)."""
    recorded = _read(path)
    key = canonicalize_name(package)
    if key not in recorded:
        return False
    del recorded[key]
    _write(path, recorded)
    return True


def verify_plugin_namespaces() -> None:
    """Check the installed plugin packages' namespaces against the installation's pin record.

    Call once at program start. Raises ``PluginNamespaceChanged`` or ``PinRecordError``.
    Returns silently when there is no installation to hold a record.

    Since: v1.0.0
    """
    try:
        bootstrap = current().bootstrap_dir
    except NoInstallationError:
        return
    check_pins(namespace_table().namespaces, bootstrap / PIN_FILE)
