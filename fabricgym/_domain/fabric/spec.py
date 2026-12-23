"""FabricSpec: the single user-authored fabric YAML model. Composes domain
types; the resolver (application layer) turns it into the multi-file inputs.
FabricSpec carries portable intent only (topology/size/roles/addressing plan);
`where`/inventory/credentials/gnmi/mgmt live in SiteSpec (fabricgym._domain.fabric.site).
See docs/site/contributing/design/fabric-model.md#fabric-file."""

from __future__ import annotations

import ipaddress
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from fabricgym._domain.fabric.gnmi import GnmiConfig, GnmiTlsMode

if TYPE_CHECKING:
    from fabricgym._domain.fabric.graph import ExpandedGraph

# extra='forbid' everywhere in the authoring model so a misspelled key fails
# loudly at load time instead of being silently dropped. Without it, e.g.
# `gnmi: { credentials: x }` (a typo for `credential_ref`) would parse clean
# and leave mTLS gNMI with no client cert.
_FORBID = ConfigDict(extra="forbid")


class GnmiSpec(BaseModel):
    """All-optional partial of GnmiConfig so cascade tiers can set a subset.

    Site plumbing (fabricgym._domain.fabric.site.SiteNodeSpec) imports this class.
    """

    model_config = _FORBID

    port: int | None = Field(default=None, description="gNMI target port on the device.")
    tls_mode: GnmiTlsMode | None = Field(
        default=None,
        description=(
            "gNMI transport security: 'insecure' (plaintext), 'skip-verify' "
            "(TLS, no cert check), 'mtls-skip-verify' (mutual TLS, no cert "
            "check), or 'mtls-verify' (mutual TLS, full verification). "
            "Recorded per-node in a SiteNodeSpec, not here."
        ),
    )
    credential_ref: str | None = Field(
        default=None,
        description=(
            "Name of a credential in the credential store (e.g. a "
            "GnmiMtlsCredential) used to authenticate this gNMI session."
        ),
    )

    def to_config(self) -> GnmiConfig:
        if self.port is None:
            raise ValueError("gnmi.port is required after cascade resolution")
        data: dict[str, Any] = {"port": self.port}
        if self.tls_mode is not None:
            data["tls_mode"] = self.tls_mode
        if self.credential_ref is not None:
            data["credential_ref"] = self.credential_ref
        return GnmiConfig.model_validate(data)


class NodeConfigSpec(BaseModel):
    """Verbatim device config carried with the fabric (config-only fidelity)."""

    model_config = _FORBID

    mode: Literal["managed", "verbatim"] = Field(
        default="managed",
        description=(
            "'managed' (default): fabricgym renders this node's config from "
            "profiles/templates as usual. 'verbatim': the blob at `source` is "
            "pushed as-is and no fabricgym routing/QoS templates are applied. "
            "Exclusive per node — a verbatim node gets no managed rendering."
        ),
    )
    source: str | None = Field(
        default=None,
        description="Path to the verbatim config blob, relative to the fabric file. Required when mode: verbatim.",
    )
    nos: str | None = Field(
        default=None,
        description=(
            "NOS the verbatim blob was authored for (e.g. 'sonic', 'frr'). "
            "`fabric build` fails loudly if this mismatches the target role's "
            "NOS instead of silently pushing an incompatible config."
        ),
    )


class L2Config(BaseModel):
    """Fabric-owned L2 intent for a tier's switch nodes: one VLAN bridging
    the node's bound links, optionally with an SVI gateway. Authored in the
    `defaults:`/`roles:`/`nodes:` cascade; tiers merge field-wise (VLAN
    typically at `roles:`, `svi_ip` at `nodes:` — leaves can share a VLAN,
    never an SVI address), so every field is optional per tier.
    ``resolved()`` enforces completeness once the cascade collapses."""

    model_config = _FORBID

    vlan: int | None = Field(
        default=None, ge=1, le=4094, description="VLAN id bridging the node's bound links."
    )
    member_links: Literal["all", "host", "fabric"] | None = Field(
        default=None, description="Which bound links join the VLAN (default: all)."
    )
    svi_ip: str | None = Field(
        default=None,
        description="Optional VLAN_INTERFACE gateway, CIDR (e.g. '192.0.2.1/24').",
    )
    tagged: bool | None = Field(default=None, description="Tag VLAN members (default: false).")

    @field_validator("svi_ip")
    @classmethod
    def _svi_ip_cidr(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if "/" not in v:
            raise ValueError(f"l2.svi_ip must be CIDR notation (got {v!r})")
        ipaddress.ip_interface(v)
        return v

    def resolved(self) -> "L2Config":
        """The cascade-collapsed block with defaults applied. ``vlan`` is
        required once any l2 intent is declared — a gateway without a VLAN
        is unrealizable."""
        if self.vlan is None:
            raise ValueError(
                "l2 declared without `vlan`; set it at the defaults:/roles:/nodes: tier"
            )
        return self.model_copy(
            update={
                "member_links": self.member_links or "all",
                "tagged": self.tagged if self.tagged is not None else False,
            }
        )


class CounterPollConfig(BaseModel):
    """How often a switch refreshes its hardware counters, per counter group.

    Authored in the `defaults:`/`roles:`/`nodes:` cascade for switch roles
    only; tiers merge field-wise, so a `nodes:` entry can refine one group and
    inherit the rest. A group left unset keeps the device's own interval.
    Intervals are in milliseconds. The device's driver sets the bounds each
    group accepts; a fabric asking for more than the driver can honour is
    refused at build.

    Since: v1.0.0
    """

    model_config = _FORBID

    port_ms: int | None = Field(
        default=None,
        ge=1,
        description="Polling interval in milliseconds for the port counters.",
    )
    queue_watermark_ms: int | None = Field(
        default=None,
        ge=1,
        description="Polling interval in milliseconds for the queue watermarks.",
    )
    pg_watermark_ms: int | None = Field(
        default=None,
        ge=1,
        description="Polling interval in milliseconds for the priority-group watermarks.",
    )

    @model_validator(mode="after")
    def _at_least_one(self) -> "CounterPollConfig":
        if (
            self.port_ms is None
            and self.queue_watermark_ms is None
            and self.pg_watermark_ms is None
        ):
            raise ValueError(
                "counter_poll needs at least one of port_ms, queue_watermark_ms, pg_watermark_ms"
            )
        return self


class RoleConfig(BaseModel):
    """Per-tier or per-node role configuration. Used at three cascading
    tiers — `defaults:` (fabric-wide), `roles:` (per role, e.g. `spine:`),
    and `nodes:` (per node name) — each tier overriding the one below it."""

    model_config = _FORBID

    nos: str | None = Field(
        default=None,
        description=(
            "Network OS for this tier, e.g. 'sonic', 'frr', 'nxos'. Combines "
            "with `role`/`presets` to auto-pick a shipped DeviceProfile. "
            "Mutually exclusive with `profile` (naming a profile directly)."
        ),
    )
    version: str | None = Field(
        default=None,
        description="NOS version/image tag for this tier, e.g. '202012' for SONiC.",
    )
    mtu: int | None = Field(
        default=None, description="Interface MTU in bytes applied to this tier's links."
    )
    presets: list[str] | None = Field(
        default=None,
        description=(
            "Named config presets to layer onto the auto-picked profile, e.g. "
            "['frr-bgp']. Mutually exclusive with `profile`. `routing:` is "
            "sugar for a single preset: `routing: X` == `presets: [X]`."
        ),
    )
    routing: str | None = Field(
        default=None,
        description="Sugar for a single routing preset: `routing: X` is equivalent to `presets: [X]` (e.g. 'frr-bgp', 'bird-bgp').",
    )
    profile: str | None = Field(
        default=None,
        description=(
            "Name a DeviceProfile directly, skipping the auto-pick from "
            "nos/presets/routing. Mutually exclusive with `nos`/`presets`/`routing` "
            "at the same tier."
        ),
    )
    l1_speed_mode: str | None = Field(
        default=None, description="Physical-layer speed mode override for this tier's interfaces."
    )
    config: NodeConfigSpec | None = Field(
        default=None,
        description=(
            "Verbatim device config for config-only fidelity. Valid "
            "only at the `nodes:` tier (per-node) — rejected at the "
            "`defaults:`/`roles:` tiers."
        ),
    )
    qos: str | None = Field(
        default=None,
        description=(
            "Named QoS profile, e.g. 'roce-lossless' — one of the values in "
            "QOS_VOCABULARY. Cascades across tiers like `nos`/`routing`. "
            "Recorded on the resolved BoundNode; deploy renders the "
            "matching switch QoS config (SONiC). Also the value a future "
            "experiment `requires:` block will check against. 'roce-lossless' "
            "enables PFC on priorities 3 and 4 and relies on the switch's "
            "DSCP-to-traffic-class map sending DSCP 3 and 4 to traffic classes "
            "3 and 4, as SONiC's default AZURE map does, so mark RoCE traffic "
            "DSCP 3 or 4. Where any other DSCP value lands is not standard: it "
            "depends on the platform's QoS template, so such traffic is not "
            "lossless and may share a class with other traffic. Read a switch's "
            "maps with `sonic-cfggen -d --var-json DSCP_TO_TC_MAP`, and which map "
            "and PFC priorities each port uses with "
            "`sonic-cfggen -d --var-json PORT_QOS_MAP`."
        ),
    )
    l2: L2Config | None = Field(
        default=None,
        description=(
            "Fabric-owned L2 intent (vlan/member_links/tagged/svi_ip) for "
            "this tier's switch nodes. Cascades field-wise like other "
            "RoleConfig fields; `svi_ip` belongs at the `nodes:` tier."
        ),
    )
    counter_poll: CounterPollConfig | None = Field(
        default=None,
        description=(
            "How often this tier's switches refresh their hardware counters "
            "(`port_ms`, `queue_watermark_ms`, `pg_watermark_ms`, in "
            "milliseconds). Switch roles only: `roles.host` and host nodes "
            "refuse it, and a `defaults:` block reaches switches alone. "
            "Cascades field-wise like `l2`. The device's driver must support "
            "it and accept the interval, or `fabric build` refuses."
        ),
    )


class ChassisSpec(BaseModel):
    """Emulator chassis (e.g. AresONE) whose ports attach as single-port hosts.

    `host` is the connection target; its first DNS label is the cable-reference
    name used in `inventory.cables` and as the materialized hosts' chassis tag.
    `sysname` is the chassis LLDP system name, used by `fabric discover` to find
    the chassis's ports in the leaves' neighbor tables when `host` is a bare IP
    (whose first label isn't the sysname). `port_count` caps how many observed
    ports `discover` materializes (default: all observed).

    Site plumbing (fabricgym._domain.fabric.site.SiteInventorySpec) imports this class.
    """

    model_config = _FORBID

    kind: str = Field(description="Chassis platform kind, e.g. 'aresone'.")
    host: str = Field(
        description=(
            "Connection target for the chassis (hostname or IP). Its first "
            "DNS label is used as the cable-reference name in "
            "`inventory.cables` and as the materialized hosts' chassis tag."
        )
    )
    credentials: str | None = Field(
        default=None,
        description="Name of a credential in the credential store for connecting to the chassis.",
    )
    sysname: str | None = Field(
        default=None,
        description=(
            "Chassis LLDP system name. Used by `fabric discover` to find the "
            "chassis's ports in the leaves' neighbor tables when `host` is a "
            "bare IP whose first DNS label isn't the sysname."
        ),
    )
    port_count: int | None = Field(
        default=None,
        description="Caps how many observed ports `discover` materializes as hosts. Defaults to all observed ports.",
    )


class LinkAddressSpec(BaseModel):
    """Explicit per-link IPs (imported from clab or hand-authored)."""

    model_config = _FORBID

    a: tuple[str, int] = Field(description="One link endpoint as [node name, port index].")
    b: tuple[str, int] = Field(description="The other link endpoint as [node name, port index].")
    a_ip: str | None = Field(
        default=None, description="CIDR address for endpoint `a`, e.g. '192.0.2.0/31'."
    )
    b_ip: str | None = Field(
        default=None, description="CIDR address for endpoint `b`, e.g. '192.0.2.1/31'."
    )


class AddressingSpec(BaseModel):
    """The addressing PLAN (portable). Realization mode lives in the site file."""

    model_config = _FORBID

    fabric_base: str | None = Field(
        default=None,
        description=(
            "CIDR pool switch-to-switch (fabric) links are allocated from, "
            "e.g. '198.51.100.0/24'. Part of the portable design — it travels "
            "with the fabric so redeploying elsewhere reproduces the same "
            "L3 layout and results stay comparable."
        ),
    )
    host_base: str | None = Field(
        default=None,
        description="CIDR pool leaf-to-host links are allocated from, e.g. '203.0.113.0/24'.",
    )
    fabric_prefix: int | None = Field(
        default=None,
        description="Prefix length for allocated fabric (switch-to-switch) links, e.g. 31.",
    )
    host_prefix: int | None = Field(
        default=None, description="Prefix length for allocated leaf-to-host links, e.g. 24."
    )
    links: list[LinkAddressSpec] = Field(
        default=[],
        description=(
            "Explicit per-link IP overrides (imported from clab or "
            "hand-authored), taking precedence over pool allocation for the "
            "listed endpoints."
        ),
    )


_DEFAULT_TIER: dict[str, int] = {
    "super_spine": 2,
    "spine": 1,
    "leaf": 0,
    "rail": 0,
    "host": -1,
}


class ExplicitNodeSpec(BaseModel):
    """One node in an explicit-graph fabric (`topology: explicit`)."""

    model_config = _FORBID

    name: str = Field(
        description="Node name, canonical everywhere downstream — used by site inventory, cables, and per-node overrides."
    )
    role: str = Field(
        description="Node role: one of the NodeRole values (super_spine, spine, leaf, rail, host)."
    )
    tier: int | None = Field(
        default=None,
        description=(
            "Explicit tier override for topology layout. Optional — derived "
            "from `role` when omitted (super_spine=2, spine=1, leaf/rail=0, "
            "host=-1)."
        ),
    )


class ExplicitLinkSpec(BaseModel):
    """One link in an explicit-graph fabric."""

    model_config = _FORBID

    a: tuple[str, int] = Field(description="One link endpoint as [node name, port index].")
    b: tuple[str, int] = Field(description="The other link endpoint as [node name, port index].")


class ExplicitGraphSpec(BaseModel):
    """Hand-authored topology graph. Required when `topology: explicit`; the
    import target and escape hatch for graphs the templates (clos/flat/
    point_to_point/rail_optimized) can't express."""

    model_config = _FORBID

    nodes: list[ExplicitNodeSpec] = Field(description="Every node in the fabric, by name.")
    links: list[ExplicitLinkSpec] = Field(
        description="Every link in the fabric, referencing node names from `nodes:`. Each [node, port] pair may be used by at most one link."
    )

    def to_expanded_graph(self) -> "ExpandedGraph":
        from fabricgym._domain.fabric.graph import (
            ExpandedGraph,
            GraphLink,
            GraphNode,
            NodeRole,
        )

        names = {n.name for n in self.nodes}
        used_ports: dict[tuple[str, int], int] = {}
        for link in self.links:
            for node, port in (link.a, link.b):
                if node not in names:
                    raise ValueError(f"link references unknown node: {node!r}")
                used_ports[(node, port)] = used_ports.get((node, port), 0) + 1
        for (node, port), count in used_ports.items():
            if count > 1:
                raise ValueError(f"port {port} on node {node!r} used by {count} links")
        nodes = [
            GraphNode(
                name=n.name,
                role=NodeRole(n.role),
                tier=n.tier if n.tier is not None else _DEFAULT_TIER[NodeRole(n.role).value],
            )
            for n in self.nodes
        ]
        links = [
            GraphLink(src_node=lk.a[0], src_port=lk.a[1], dst_node=lk.b[0], dst_port=lk.b[1])
            for lk in self.links
        ]
        return ExpandedGraph(nodes=nodes, links=links)


class FabricSpec(BaseModel):
    """The portable fabric definition — WHAT to build: topology shape, size,
    per-role NOS/routing/QoS, and the addressing plan. Deliberately excludes
    `where:`, FQDNs, cables, chassis, credentials, gNMI endpoints, and mgmt
    addressing — those are per-site plumbing and live in SiteSpec."""

    model_config = _FORBID

    fabric: str = Field(description="Fabric name; must match the file stem.")
    topology: str = Field(
        description=(
            "Topology template name: 'clos', 'flat', 'point_to_point', "
            "'rail_optimized', or 'explicit' (hand-authored graph via `graph:`)."
        )
    )
    size: dict[str, int] = Field(
        default={},
        description=(
            "Template parameters, keyed by name — e.g. for 'clos': "
            "spines, leaves, hosts_per_leaf, super_spines. Valid keys "
            "depend on `topology`; must be empty for `topology: explicit`."
        ),
    )
    defaults: RoleConfig | None = Field(
        default=None, description="Fabric-wide role config, the lowest-priority cascade tier."
    )
    roles: dict[str, RoleConfig] = Field(
        default={},
        description=(
            "Per-role config overrides, keyed by role name (e.g. 'spine', "
            "'leaf'). Overrides `defaults:` for all nodes of that role."
        ),
    )
    nodes: dict[str, RoleConfig] = Field(
        default={},
        description=(
            "Per-node config overrides, keyed by fabric node name (e.g. "
            "'leaf2'). Highest-priority cascade tier; the only tier where "
            "`config:` (verbatim device config) is allowed."
        ),
    )
    addressing: AddressingSpec | None = Field(
        default=None,
        description="The portable L3 addressing plan (pool bases/prefixes or explicit per-link IPs).",
    )
    graph: ExplicitGraphSpec | None = Field(
        default=None,
        description="Hand-authored topology graph. Required when topology: explicit; must be absent otherwise.",
    )
