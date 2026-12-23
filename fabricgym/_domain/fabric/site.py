"""SiteSpec: the per-deployment-target authoring model (where a fabric lands).

Pairs with FabricSpec (what to build). See
docs/site/contributing/design/fabric-model.md#site-file.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from fabricgym._config.fabric_paths import resolve_named
from fabricgym._domain.fabric.spec import ChassisSpec, GnmiSpec

_FORBID = ConfigDict(extra="forbid")


def is_ip_literal(raw: str) -> bool:
    """True when a host string is a bare IP (v4 or v6) — no sysname is
    derivable from it (the first-DNS-label rule would turn '192.0.2.10'
    into '192')."""
    try:
        ipaddress.ip_address(raw)
    except ValueError:
        return False
    return True


class HostBinding(BaseModel):
    """One site host entry: identity (`name`) and/or dial string (`ip`).

    Plain-string entries normalize via ``HostBinding.of``: an IP literal is
    an ip-only binding, anything else a name-only binding. `{name, ip}` is
    the no-DNS form — fabricgym dials the ip and validates the name.
    """

    model_config = _FORBID

    name: str | None = Field(
        default=None,
        description=(
            "Hostname or FQDN: the node's identity. Its first DNS label is "
            "what the switch's reported hostname and its LLDP system name "
            "are matched against (deploy pre-flight, drift checks, "
            "`fabric discover`), so it must not be an IP literal. Without "
            "`ip`, it is also the connection target (resolved via DNS)."
        ),
    )
    ip: str | None = Field(
        default=None,
        description=(
            "Connection target (IPv4 or IPv6 literal) that SSH and gNMI dial. "
            "With `name` set, `name` remains the identity checked against "
            "the switch, so no DNS entry is needed. IP-only: there is no "
            "hostname expectation; deploy accepts and records whatever "
            "hostname the switch reports."
        ),
    )

    @model_validator(mode="after")
    def _at_least_one_and_shapes(self) -> "HostBinding":
        if self.name is None and self.ip is None:
            raise ValueError("host binding needs at least one of 'name' or 'ip'")
        if self.name is not None and not self.name.strip():
            raise ValueError("'name' must be a non-empty hostname")
        if self.ip is not None and not self.ip.strip():
            raise ValueError("'ip' must be a non-empty IP literal")
        if self.name is not None and is_ip_literal(self.name):
            raise ValueError(
                f"'name' must be a hostname, got IP literal {self.name!r} — put it under 'ip'"
            )
        if self.ip is not None and not is_ip_literal(self.ip):
            raise ValueError(f"'ip' must be an IP literal, got {self.ip!r} — put it under 'name'")
        return self

    @classmethod
    def of(cls, entry: "str | HostBinding") -> "HostBinding":
        if isinstance(entry, HostBinding):
            return entry
        return cls(ip=entry) if is_ip_literal(entry) else cls(name=entry)

    @property
    def host(self) -> str:
        """The identity field value downstream (`InventoryNode.host`)."""
        return self.name if self.name is not None else self.ip  # type: ignore[return-value]

    @property
    def control_address(self) -> str | None:
        """Dial override: only set when `name` carries identity and `ip` dials."""
        return self.ip if self.name is not None else None


# A positional list binds the role's fabric nodes in natural-sort order of their
# names (spine2 before spine10); an explicit {fabric_node_name: host} map binds by
# name (docs/site/contributing/design/fabric-model.md#d-canonical-names).
RoleHosts = list[str | HostBinding] | dict[str, str | HostBinding]


class SiteNodeSpec(BaseModel):
    """Per-node site plumbing, keyed by FABRIC node name (fabric names are canonical)."""

    model_config = _FORBID

    gnmi: GnmiSpec | None = Field(
        default=None, description="gNMI wiring (port/tls_mode/credential_ref) for this node."
    )
    credential_ref: str | None = Field(
        default=None,
        description="Name of a credential in the credential store used for this node's SSH/management connection.",
    )
    convergence: Literal["strict", "permissive"] | None = Field(
        default=None,
        description="Per-node override of the site's convergence policy.",
    )
    initial_config: str | None = Field(
        default=None,
        description=(
            "Path (relative to this site file) to a full native config the "
            "switch should start from on FIRST deploy (the NOS's native config "
            "file). "
            "Strict: becomes the frozen baseline the whole-file contract is "
            "attested against. Permissive: warns + asks confirmation (it is "
            "usually unnecessary — the likely intent was strict), then the "
            "file ⊕ spec is recorded as the baseline with NO reload. Inert "
            "once a deploy stash exists."
        ),
    )


class SiteInventorySpec(BaseModel):
    """Physical inventory: how fabric nodes map to real hosts and
    how they're cabled. Not needed for containerlab sites."""

    model_config = _FORBID

    spines: RoleHosts = Field(
        default=[],
        description=(
            "Hosts bound to the fabric's spine nodes: either a positional "
            "list (binds spine1, spine2, ... spine10 in natural sort order) "
            "or an explicit {fabric_node: host} map when order is unclear."
        ),
    )
    leaves: RoleHosts = Field(
        default=[],
        description="Hosts bound to the fabric's leaf nodes; positional list or explicit {fabric_node: host} map (see `spines`).",
    )
    super_spines: RoleHosts = Field(
        default=[],
        description="Hosts bound to the fabric's super_spine nodes; positional list or explicit {fabric_node: host} map (see `spines`).",
    )
    rails: RoleHosts = Field(
        default=[],
        description="Hosts bound to the fabric's rail nodes; positional list or explicit {fabric_node: host} map (see `spines`).",
    )
    hosts: RoleHosts = Field(
        default=[],
        description="Hosts bound to the fabric's host nodes; positional list or explicit {fabric_node: host} map (see `spines`).",
    )
    cables: list[dict[str, Any]] = Field(
        default=[],
        description=(
            "Explicit cable plant (used when LLDP discovery isn't available "
            "or to override it). Endpoints use FABRIC node names, not "
            "hostnames — never a role list host."
        ),
    )
    credentials: str | None = Field(
        default=None,
        description="Default credential store name for inventory hosts that don't set their own `credential_ref`/chassis credentials.",
    )
    chassis: ChassisSpec | None = Field(
        default=None,
        description="Emulator chassis (e.g. AresONE) whose ports attach as single-port hosts.",
    )


class SiteAddressingSpec(BaseModel):
    """How this site REALIZES the fabric's addressing plan."""

    model_config = _FORBID

    mode: Literal["allocate", "adopt", "none"] | None = Field(
        default=None,
        description=(
            "'allocate': fabricgym picks IPs from the fabric's pools and "
            "pushes them at deploy time. 'adopt': the fabric already has "
            "IPs; build leaves L3 unset and `fabric adopt` reads them from "
            "the live devices afterwards. 'none': L3 is not "
            "managed for this site (L2-only labs). Default is derived from "
            "`where` when omitted."
        ),
    )


class SiteSpec(BaseModel):
    """The per-deployment-target authoring model — WHERE a fabric lands:
    platform, inventory/credentials, gNMI wiring. Pairs
    with a FabricSpec at build time; a built-in `local` site (containerlab,
    mode: allocate) is used when `--site` is omitted."""

    model_config = _FORBID

    site: str = Field(description="Site name; must match the file stem.")
    where: str = Field(
        default="containerlab",
        description=(
            "Deployment platform: the name of a platform file, e.g. 'containerlab', "
            "'physical', 'physical-l2' or 'nic-host' (`fabricgym fabric list platforms`)."
        ),
    )
    convergence: Literal["strict", "permissive"] | None = Field(
        default=None,
        description=(
            "What the deploy contract covers at this site. 'permissive': "
            "only spec-declared objects are enforced; the rest of the switch "
            "is unknown, reported informationally, never touched (default — "
            "safe on shared switches). 'strict': the whole config is the "
            "contract — any deviation from baseline+spec fails attestation "
            "and is healed by a config reload of the intended config "
            "(dedicated switches only; the fallback reload is disruptive)."
        ),
    )
    inventory: SiteInventorySpec | None = Field(
        default=None,
        description=(
            "Host inventory and cable plant for a platform on real devices (such as "
            "physical). Omit for containerlab and nic-host."
        ),
    )
    nodes: dict[str, SiteNodeSpec] = Field(
        default={},
        description="Per-node site plumbing (gNMI, credential_ref, convergence override), keyed by FABRIC node name (fabric names are canonical) — never by hostname.",
    )
    addressing: SiteAddressingSpec | None = Field(
        default=None,
        description="How this site realizes the fabric's addressing plan (its mode).",
    )
    credentials: str | dict[str, Any] | None = Field(
        default=None,
        description="Credentials-file label stamped into the bound (and carried into the deployed artifact, so `run` finds the store without --credentials). Per-host credential_refs are resolved against this file. String label only; inline stores are rejected at build.",
    )
    ssh_host: str | None = Field(
        default=None,
        description=(
            "SSH target (user@host or host) for a platform whose deployer drives one host, "
            "such as `nic-host`. Build copies it into the bound; `fabric deploy "
            "--ssh-host` overrides it."
        ),
    )
    plugins: dict[str, dict[str, Any]] = Field(
        default={},
        description="Per-plugin settings, keyed by the plugin's short name (e.g. `acme`). Deploy copies the block into the deployed topology and a methodology reads it through the target, validated by the plugin's own model; relative paths in it resolve against this file's directory.",
    )

    # Where this spec was loaded from. Not a schema field: it's the base
    # directory relative paths authored in the site file (`initial_config`)
    # resolve against, recorded by `load_site_spec` and never serialized.
    _source_dir: Path | None = PrivateAttr(default=None)

    @property
    def source_dir(self) -> Path | None:
        """Directory of the site file this spec was loaded from, if any."""
        return self._source_dir


LOCAL_SITE = SiteSpec(site="local", where="containerlab")


def load_site_spec(ref: str, read_dirs: list[Path]) -> SiteSpec:
    """Resolve a site by bare label (sites/<ref>.yaml across read_dirs) or path.

    'local' is built in and never touches disk.
    """
    if ref == "local":
        return LOCAL_SITE
    path = (
        Path(ref)
        if ("/" in ref or ref.endswith(".yaml"))
        else resolve_named("sites", ref, read_dirs)
    )
    spec = SiteSpec.model_validate(yaml.safe_load(path.read_text()))
    if spec.site != path.stem:
        raise ValueError(f"site name {spec.site!r} must match file stem {path.stem!r}")
    spec._source_dir = path.parent.resolve()
    return spec
