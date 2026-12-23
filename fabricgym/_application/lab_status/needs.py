"""What a pipeline needs before it can be built, deployed and tested, per platform.

The rules are keyed by the platform's deployer (``containerlab``, ``physical``,
``nic-host``), so a lab's renamed copy of a platform file, or ``physical-l2``,
gets the rules of the deployer it uses. A deployer core has no rules for (one a
plugin adds) needs nothing beyond its files and their references.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from fabricgym._domain.fabric.platform import default_deployer_for
from fabricgym._domain.fabric.site import SiteSpec
from fabricgym._domain.fabric.site_logins import is_unset, login_fields

from .models import Need
from .references import LabFile, Located, Ref, locate


@dataclass(frozen=True)
class PlatformNeeds:
    """What a pipeline on one deployer needs beyond its spec and the files it names."""

    credentials: bool = False
    """The site names a credential store, and every login it names is in it."""
    inventory: bool = False
    """The site has an ``inventory``."""
    discover: bool = False
    """A discovered file is written (``fabric discover``) before the build."""
    ssh_host: bool = False
    """The site sets ``ssh_host``."""
    deploy_step: bool = True
    """Deploy is a step of its own; False where ``run`` deploys a bound topology itself."""
    site_file: bool = True
    """The pipeline needs a site file; False where the built-in local site serves."""


#: The rules, by deployer.
PLATFORM_NEEDS: Final[Mapping[str, PlatformNeeds]] = {
    "containerlab": PlatformNeeds(deploy_step=False, site_file=False),
    "physical": PlatformNeeds(credentials=True, inventory=True, discover=True),
    "nic-host": PlatformNeeds(ssh_host=True),
}

#: What a user fills in for each rule, keyed by ``PlatformNeeds`` field name.
RULE_PHRASES: Final[Mapping[str, str]] = {
    "credentials": "switch logins, in a credential store",
    "inventory": "switch addresses and cabling (or run Discover)",
    "discover": "a Discover run against the switches",
    "ssh_host": "the host's SSH address",
}

#: Rules that are not things a user fills in.
UNPHRASED: Final = frozenset({"deploy_step", "site_file"})

#: What a user fills in for an endpoint chassis.
CHASSIS_PHRASE: Final = "the chassis address and login"

_NOTHING_MORE: Final = PlatformNeeds()


def deployer_of(platform: str, read_dirs: Sequence[Path]) -> str:
    """The deployer platform ``platform`` uses: its file's ``deployer:``, else the default."""
    loc = locate("platform", platform, read_dirs)
    if loc.path is not None:
        data = LabFile.read("platform", {"name": platform}, loc.rel, loc.path).data
        if isinstance(data, dict) and isinstance(data.get("deployer"), str):
            return str(data["deployer"])
    return default_deployer_for(platform)


def needs_for(deployer: str) -> PlatformNeeds:
    """The rules for ``deployer``; an unknown deployer needs nothing more."""
    return PLATFORM_NEEDS.get(deployer, _NOTHING_MORE)


def fill_argv(argv: Sequence[Any], values: Mapping[str, str]) -> list[str] | None:
    """A description argv with its ``{placeholders}`` filled from ``values``.

    A nested list is an optional group, dropped when a placeholder in it has no
    value; a required placeholder without one gives None.
    """
    out: list[str] = []
    for token in argv:
        if isinstance(token, list):
            group = fill_argv(token, values)
            if group is not None:
                out.extend(group)
            continue
        try:
            out.append(str(token).format_map(values))
        except KeyError:
            return None
    return out


def scaffold(
    kinds: Mapping[str, Mapping[str, Any]], kind: str, values: Mapping[str, str]
) -> list[str] | None:
    """The kind's scaffold argv from the description, filled, or None if it has none."""
    entry = kinds.get(kind, {}).get("scaffold")
    return None if entry is None else fill_argv(entry["argv"], values)


def file_need(
    kind: str,
    loc: Located,
    file: LabFile | None,
    *,
    reason_missing: str,
    scaffold_argv: list[str] | None,
    error: str | None = None,
) -> Need:
    """The need for one of the pipeline's own files (its spec or its site)."""
    if loc.state == "missing":
        return Need(
            kind=kind,
            path=loc.rel,
            state="missing",
            reason=reason_missing,
            scaffold=scaffold_argv,
        )
    why = loc.reason or (file.error if file is not None else None) or error
    if why is not None:
        return Need(kind=kind, path=loc.rel, state="broken", reason=why)
    return Need(kind=kind, path=loc.rel, state="present")


def ref_needs(refs: Sequence[Ref], kinds: Mapping[str, Mapping[str, Any]], lab: str) -> list[Need]:
    """One need per reference a pipeline's file makes.

    A login inside a store that is missing or broken is left out: the store's
    own need says what to do first. So is a login not set yet.
    """
    out = []
    for ref in refs:
        if ref.entry and (ref.state == "missing" or is_unset(ref.value)):
            continue  # a login not set yet is the site's own need (`unset_field_needs`)
        argv = None
        if ref.state == "missing" and not ref.entry:
            argv = scaffold(kinds, ref.kind, {"name": ref.value, "lab": lab})
        out.append(
            Need(
                kind=ref.kind,
                path=ref.edge.to_path,
                state=ref.state,
                reason=ref.reason,
                field=ref.edge.field,
                scaffold=argv,
            )
        )
    return out


def platform_needs(rules: PlatformNeeds, where: str, site: SiteSpec, site_rel: str) -> list[Need]:
    """The needs a deployer's rules add for a site file that validates."""
    out = []
    if isinstance(site.credentials, dict):
        out.append(
            Need(
                kind="credentials",
                path=None,
                state="broken",
                reason="`credentials:` is an inline store; build takes a store's label only",
                field="credentials",
            )
        )
    elif rules.credentials and site.credentials is None:
        out.append(
            Need(
                kind="credentials",
                path=None,
                state="missing",
                reason=f"a {where} site names its credential store in `credentials:`",
                field="credentials",
            )
        )
    if rules.inventory:
        has = site.inventory is not None
        out.append(
            Need(
                kind="site",
                path=site_rel,
                state="present" if has else "missing",
                reason=None if has else f"a {where} site lists its switches under `inventory:`",
                field="inventory",
            )
        )
    if rules.ssh_host:
        has = bool(site.ssh_host)
        out.append(
            Need(
                kind="site",
                path=site_rel,
                state="present" if has else "missing",
                reason=None if has else f"a {where} site names the host to drive in `ssh_host:`",
                field="ssh_host",
            )
        )
    return out


def unset_field_needs(site: SiteSpec, site_rel: str) -> list[Need]:
    """A need for each field a site scaffold leaves for the user, on any platform.

    A login field that is empty or still the scaffold's placeholder is missing,
    and so is a chassis with no ``host``. Neither need quotes the field's value.
    """
    out = [
        Need(
            kind="site",
            path=site_rel,
            state="missing",
            reason=f"`{field}` names no login yet: set it to an entry of the credential store",
            field=field,
        )
        for field, label in login_fields(site)
        if is_unset(label)
    ]
    chassis = site.inventory.chassis if site.inventory is not None else None
    if chassis is not None:
        has = bool(chassis.host.strip())
        out.append(
            Need(
                kind="site",
                path=site_rel,
                state="present" if has else "missing",
                reason=None if has else "the chassis's address goes in `inventory/chassis/host`",
                field="inventory/chassis/host",
            )
        )
    return out
