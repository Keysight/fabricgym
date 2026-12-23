"""Where a site file names logins: the labels it picks out of its credential store.

A site's own top-level ``credentials`` names a credentials file. Every path in
``LOGIN_PATHS`` instead holds a *login label*, an entry inside that file. The
installation description builds its ``entry_of`` references from this list, and
``tests/unit/installation/test_description.py`` checks it against ``SiteSpec``.

An empty label, or the ``PLACEHOLDER_LOGIN`` a site scaffold writes, is a login
not set yet: it names no entry.
"""

from __future__ import annotations

from typing import Final

from fabricgym._domain.fabric.site import SiteSpec

#: Paths in a site file (slash-separated, ``*`` for any key) whose value is a login label.
LOGIN_PATHS: Final[tuple[str, ...]] = (
    "inventory/credentials",
    "inventory/chassis/credentials",
    "nodes/*/credential_ref",
    "nodes/*/gnmi/credential_ref",
)


#: The login label a site scaffold writes for the user to replace.
PLACEHOLDER_LOGIN: Final = "CHANGE-ME"


def is_unset(label: str) -> bool:
    """Whether ``label`` is a login not set yet: empty, or the scaffold's placeholder."""
    return label.strip() in ("", PLACEHOLDER_LOGIN)


def login_fields(site: SiteSpec) -> list[tuple[str, str]]:
    """Each login field ``site`` sets, as (its concrete slash path, its label), set or not."""
    fields: list[tuple[str, str | None]] = []
    inventory = site.inventory
    if inventory is not None:
        fields.append(("inventory/credentials", inventory.credentials))
        if inventory.chassis is not None:
            fields.append(("inventory/chassis/credentials", inventory.chassis.credentials))
    for name, node in site.nodes.items():
        fields.append((f"nodes/{name}/credential_ref", node.credential_ref))
        if node.gnmi is not None:
            fields.append((f"nodes/{name}/gnmi/credential_ref", node.gnmi.credential_ref))
    return [(path, label) for path, label in fields if label is not None]


def login_labels(site: SiteSpec) -> set[str]:
    """The login labels ``site`` names at ``LOGIN_PATHS``, less the ones not set yet."""
    return {label for _path, label in login_fields(site) if not is_unset(label)}
