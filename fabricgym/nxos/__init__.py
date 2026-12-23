"""NX-OS, the in-wheel driver-less NOS package (``fabricgym.nxos``).

Containerlab NX-OS is configured by its startup config, so it has no driver. Built
as an outside NOS plugin would be: it imports only core's public modules.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from fabricgym.fabric import (
    ClabImportRule,
    NosDefinition,
    ProfileRow,
    package_kind_mappings,
    package_shipped_files,
)

__all__ = ["NOS_DEFINITION"]

_ROCE_PRESETS = frozenset({"nxos-rocev2-qos", "nxos-bgp"})


# Package data directory under data/ to the workspace directory its files land in.
_SHIPPED_DIRS = {"profiles": "fabric/profiles", "configs": "fabric/configs"}


def _shipped_files() -> Mapping[str, Path]:
    """Workspace-relative path to package file, at the workspace paths the files
    had before they moved into the package."""
    return package_shipped_files(__name__, _SHIPPED_DIRS)


NOS_DEFINITION = NosDefinition(
    vendor="fabricgym",
    name="nxos",
    kind="nxos-9300v",
    aliases=frozenset({"nxos-9500v"}),
    kind_mappings=package_kind_mappings(__name__),
    profile_rows=(
        ProfileRow("nxos-9500v", "spine", _ROCE_PRESETS, "nxos-spine-roce"),
        ProfileRow("nxos-9300v", "leaf", _ROCE_PRESETS, "nxos-leaf-roce"),
    ),
    clab_import=(
        ClabImportRule("cisco_n9kv", "nxos-9500v", image_contains="9500"),
        ClabImportRule("cisco_n9kv", "nxos-9300v"),
    ),
    shipped_files=_shipped_files,
)
"""The NX-OS NOS, registered without a driver under ``fabricgym.nos``."""
