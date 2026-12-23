"""SONiC, the in-wheel NOS driver package (``fabricgym.sonic``).

Built as an outside NOS plugin would be: it imports only core's public
modules, and core reaches it only through its ``fabricgym.nos`` entry point.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from fabricgym.fabric import (
    ClabImportRule,
    DriverCapabilities,
    NosDefinition,
    ProfileRow,
    package_kind_mappings,
    package_shipped_files,
)
from fabricgym.sonic.driver import SONiCDriver
from fabricgym.sonic.telemetry import GNMI_PROFILE

__all__ = ["NOS_DEFINITION"]


# Package data directory under data/ to the workspace directory its files land in.
_SHIPPED_DIRS = {"profiles": "fabric/profiles", "configs": "fabric/configs"}


def _shipped_files() -> Mapping[str, Path]:
    """Workspace-relative path to package file, at the workspace paths the files
    had before they moved into the package."""
    return package_shipped_files(__name__, _SHIPPED_DIRS)


NOS_DEFINITION = NosDefinition(
    vendor="fabricgym",
    name="sonic",
    kind="sonic",
    aliases=frozenset({"sonic-vm"}),
    driver=SONiCDriver,
    kind_capabilities={"sonic-vm": DriverCapabilities()},
    kind_mappings=package_kind_mappings(__name__),
    profile_rows=(
        ProfileRow("sonic", "spine", frozenset({"bird-bgp"}), "sonic-spine-bgp"),
        ProfileRow("sonic", "leaf", frozenset({"bird-bgp"}), "sonic-leaf-bgp"),
        ProfileRow("sonic", "spine", frozenset({"frr-bgp"}), "sonic-spine-frr"),
        ProfileRow("sonic", "leaf", frozenset({"frr-bgp"}), "sonic-leaf-frr"),
        ProfileRow("sonic", "spine", frozenset(), "sonic-spine"),
        ProfileRow("sonic", "leaf", frozenset(), "sonic-leaf"),
        ProfileRow("sonic-vm", "spine", frozenset({"frr-bgp"}), "sonic-vm-spine-frr"),
        ProfileRow("sonic-vm", "leaf", frozenset({"frr-bgp"}), "sonic-vm-leaf-frr"),
    ),
    clab_import=(
        ClabImportRule("linux", "sonic", image_contains="docker-sonic-vs"),
        ClabImportRule("sonic-vs", "sonic"),
        ClabImportRule("sonic-vm", "sonic"),
    ),
    telemetry=GNMI_PROFILE,
    shipped_files=_shipped_files,
)
"""The SONiC NOS, registered under ``fabricgym.nos``."""
