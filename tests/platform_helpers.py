"""Platform role defaults for tests: the shipped files' blocks, and a
minimal block for in-code PlatformMapping constructions."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from fabricgym._application.fabric_resolver import with_nos_kind_mappings
from fabricgym._domain.fabric.platform import PlatformMapping, PlatformRoleDefaults
from fabricgym._domain.fabric.spec import RoleConfig

_PLATFORMS = Path(__file__).resolve().parents[1] / "fabric" / "platforms"

# Linux on every role: for tests that construct a PlatformMapping in code and
# never resolve a role cascade from it.
ROLE_DEFAULTS = PlatformRoleDefaults(
    spine=RoleConfig(nos="linux"), leaf=RoleConfig(nos="linux"), host=RoleConfig(nos="linux")
)


def shipped_platform(name: str) -> PlatformMapping:
    """The shipped platform file ``fabric/platforms/<name>.yaml``, parsed."""
    data = yaml.safe_load((_PLATFORMS / f"{name}.yaml").read_text())
    return PlatformMapping.model_validate(data)


def shipped_platform_data(name: str) -> Any:
    """The shipped platform file ``fabric/platforms/<name>.yaml`` as a build
    reads it: its own data with the installed NOS definitions' kind mappings
    underneath (``with_nos_kind_mappings``), not yet validated."""
    return with_nos_kind_mappings(yaml.safe_load((_PLATFORMS / f"{name}.yaml").read_text()))


def shipped_role_defaults(name: str) -> PlatformRoleDefaults:
    """The ``role_defaults:`` block of a shipped platform file."""
    return shipped_platform(name).role_defaults
