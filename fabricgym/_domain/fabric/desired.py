"""NOS-neutral desired-state model — the single answer to "what config does
this topology imply" for a node. Both convergence policies (strict and
permissive) consume the same NodeDesiredState, so they cannot diverge.
See docs/site/contributing/design/desired-state-deploy.md#desired-state-model.

These types are the experimental public interface a NOS driver builds on.
Every ``fields`` dict, QoS key and plan payload is written by the driver
on both sides of a comparison, so core treats them as opaque and a driver
may use its own keys.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_FORBID = ConfigDict(extra="forbid")

# Tables the merge planner knows how to reconcile. `qos` is handled at
# native-key granularity by the driver's planner, not per-op.
MergeTable = Literal[
    "interface_ip",
    "interface_mtu",
    "interface_admin",
    "vlan",
    "vlan_member",
    "svi",
    "qos",
    # Counter-polling intervals; a driver overlay table like `qos`.
    "counter_poll",
    # A VLAN member port's pre-existing router interface (its native entry
    # and its CIDRs); only ever the target of a `delete` op.
    "router_interface",
    # Link bundles (LACP). `bundle`: create (key = name, after = JSON of the
    # fields core sets) or modify (key = "<name>|<field>"). `bundle_member`
    # (key = "<bundle>|<port>"): create, or delete with `before` = the bundle
    # it was in. `bundle_interface`: a reused bundle's router interface,
    # only ever deleted (before as for `router_interface`).
    "bundle",
    "bundle_member",
    "bundle_interface",
]
"""The kinds of object a `MergeOp` reconciles: interface address, MTU and
admin state, VLANs and their members, SVIs, QoS, a member port's router
interface, and link bundles with their members and interfaces. ``qos`` keys
are driver-owned.

Since: v1.0.0
"""


_PRE_RENAME_TABLES = {
    "portchannel": "bundle",
    "portchannel_member": "bundle_member",
    "portchannel_interface": "bundle_interface",
}


class DesiredInterface(BaseModel):
    """One port as the topology wants it.

    The port keeps these settings whether or not it joins a VLAN or a
    bundle; a bundle member's own VLAN and IP config is removed first when
    it joins, because some NOSes refuse it and others leave it inert.

    Since: v1.0.0
    """

    model_config = _FORBID

    name: str = Field(description="Interface name as the NOS shows it, such as `Ethernet0`.")
    mtu: int | None = Field(
        default=None,
        description=(
            "The IP MTU the interface must carry, or None to leave it alone. A driver whose "
            "device applies the setting only to routed ports verifies the equivalent on "
            "switched ports instead of writing it."
        ),
    )
    admin_up: bool = Field(default=True, description="True to enable the interface.")
    ip: str | None = Field(
        default=None, description="IPv4 address without prefix, or None for an unaddressed port."
    )
    prefix_len: int | None = Field(default=None, description="Prefix length for `ip`.")


class DesiredVlanMember(BaseModel):
    """One (VLAN, port) membership, tagged or untagged.

    A driver derives a port's mode from all of the port's memberships. A
    VLAN member port leaves routed mode first: some NOSes refuse the
    member, others ignore its VLAN config while it is routed.

    Since: v1.0.0
    """

    model_config = _FORBID

    vlan: int = Field(description="VLAN id.")
    port: str = Field(description="Port name, or the name of a `DesiredBundle`.")
    tagged: bool = Field(default=False, description="True for tagged membership.")


class DesiredBundle(BaseModel):
    """An LACP bundle of parallel switch-to-switch links.

    The member ports keep their own `DesiredInterface` entries; VLAN
    membership moves to the bundle (one `DesiredVlanMember` with the
    bundle's name as its port).

    Since: v1.0.0
    """

    model_config = _FORBID

    name: str = Field(
        description=(
            "Bundle name. A default; the name it takes on a node is resolved against the "
            "bundles the node already has."
        )
    )
    members: list[str] = Field(description="Member port names.")
    mtu: int | None = Field(
        default=None, description="The IP MTU the bundle must carry, or None to leave it alone."
    )
    admin_up: bool = Field(default=True, description="True to enable the bundle.")


class DesiredSvi(BaseModel):
    """The routed interface of one VLAN: its address and prefix length.

    A VLAN has at most one; the interface is named after the VLAN, such as
    `Vlan3`, in the `svi` merge table.

    Since: v1.0.0
    """

    model_config = _FORBID

    vlan: int = Field(description="VLAN id the interface routes.")
    ip: str = Field(description="IPv4 address without prefix.")
    prefix_len: int = Field(description="Prefix length for `ip`.")


class DesiredQos(BaseModel):
    """The QoS profile applied to a set of ports.

    What a profile becomes on a device is the driver's business, and so are
    the keys it writes.

    Since: v1.0.0
    """

    model_config = _FORBID

    profile: str = Field(
        description="Name of an entry of the QoS vocabulary, such as `roce-lossless`."
    )
    ports: list[str] = Field(description="Names of the ports the profile applies to.")
    speed_mbps: int = Field(description="Port speed in megabits per second (100000 is 100G).")


class DesiredCounterPoll(BaseModel):
    """How often the switch refreshes its hardware counters, in milliseconds.

    A group left None keeps the device's own interval.

    Since: v1.0.0
    """

    model_config = _FORBID

    port_ms: int | None = Field(
        default=None, description="Polling interval for the port counters, in milliseconds."
    )
    queue_watermark_ms: int | None = Field(
        default=None, description="Polling interval for the queue watermarks, in milliseconds."
    )
    pg_watermark_ms: int | None = Field(
        default=None,
        description="Polling interval for the priority-group watermarks, in milliseconds.",
    )


class NodeDesiredState(BaseModel):
    """Everything fabricgym declares (and therefore OWNS) on one node.

    The ownership set -- what permissive convergence attests, and what
    teardown undoes -- is exactly the objects named here.

    Since: v1.0.0
    """

    model_config = _FORBID

    node: str = Field(description="Node name.")
    kind: str = Field(description="NOS kind, as a driver registers it.")
    interfaces: list[DesiredInterface] = Field(default=[], description="Ports the node owns.")
    vlans: list[int] = Field(default=[], description="VLAN ids the node owns.")
    vlan_members: list[DesiredVlanMember] = Field(
        default=[], description="VLAN memberships the node owns."
    )
    svis: list[DesiredSvi] = Field(default=[], description="Routed VLAN interfaces the node owns.")
    bundles: list[DesiredBundle] = Field(default=[], description="Link bundles the node owns.")
    qos: DesiredQos | None = Field(default=None, description="QoS to apply, or None for none.")
    counter_poll: DesiredCounterPoll | None = Field(
        default=None, description="Counter polling intervals to apply, or None to leave them."
    )


class LiveRouterInterface(BaseModel):
    """A pre-existing router interface on a VLAN member port.

    Recorded whole so teardown can restore exactly what deploy removed.

    Since: v1.0.0
    """

    model_config = _FORBID

    fields: dict[str, str] = Field(
        default={},
        description=(
            "The device's native entry for the interface, such as its VRF. Driver-owned and "
            "opaque to core."
        ),
    )
    cidrs: list[str] = Field(default=[], description="The interface's addresses, as CIDRs.")


class LiveBundle(BaseModel):
    """An existing bundle that holds at least one of our bundle members.

    Deploy reuses it for the desired bundle that owns its lowest-numbered
    member, and removes whatever else it must (other members' VLAN and IP
    config, journaled) before the members join.

    Since: v1.0.0
    """

    model_config = _FORBID

    fields: dict[str, str] = Field(
        default={}, description="The bundle's native fields. Driver-owned and opaque to core."
    )
    members: list[str] = Field(default=[], description="Every member port, ours or not.")
    interface: LiveRouterInterface | None = Field(
        default=None, description="The bundle's router interface, or None if it has none."
    )


class LiveNodeState(BaseModel):
    """Live state discovered WITHIN the ownership set only.

    Objects absent from the maps and lists were absent on the device (within
    scope); objects outside the desired scope are never fetched, so the diff
    engine cannot plan their removal.

    Since: v1.0.0
    """

    model_config = _FORBID

    interfaces: dict[str, DesiredInterface] = Field(
        default={}, description="Live settings of each desired port, by name."
    )
    vlans: list[int] = Field(default=[], description="Desired VLAN ids that exist.")
    vlan_members: list[DesiredVlanMember] = Field(
        default=[], description="Desired VLAN memberships that exist."
    )
    svis: list[DesiredSvi] = Field(
        default=[], description="Desired routed VLAN interfaces that exist."
    )
    qos_live: dict[str, dict[str, Any]] = Field(
        default={},
        description=(
            "Live values of exactly the native keys the driver's QoS writes would touch, as "
            "`{key: {field: value}}`. Keys and values are driver-owned and opaque to core. "
            "Empty when QoS is not desired."
        ),
    )
    overlays_live: dict[str, dict[str, dict[str, Any]]] = Field(
        default={},
        description=(
            "Live values of the native keys each further driver overlay would touch, as "
            "`{table: {key: {field: value}}}`. QoS stays in `qos_live`. Keys and values are "
            "driver-owned and opaque to core."
        ),
    )
    router_interfaces: dict[str, LiveRouterInterface] = Field(
        default={},
        description=(
            "Router interfaces on desired VLAN member ports only, by port. A VLAN member "
            "port leaves routed mode first, so the diff plans removing these."
        ),
    )
    port_bundles: dict[str, str] = Field(
        default={}, description="Each of our bundle-member ports mapped to the bundle holding it."
    )
    bundles: dict[str, LiveBundle] = Field(
        default={}, description="Only the bundles holding one of our ports, by name."
    )
    bundle_names: list[str] = Field(
        default=[],
        description="Every bundle name on the node, to pick a free default.",
    )
    port_vlans: dict[str, list[DesiredVlanMember]] = Field(
        default={},
        description="Each bundle-member port's VLAN memberships, in any VLAN.",
    )

    def overlay_live(self, table: str) -> dict[str, dict[str, Any]]:
        """Live values for one driver overlay table (`qos` reads `qos_live`).

        Since: v1.0.0
        """
        if table == "qos":
            return self.qos_live
        return self.overlays_live.get(table, {})


class MergeOp(BaseModel):
    """One reconciliation operation.

    `before` is recorded for forced modifies and for deletes (an object
    removed because it contradicts the spec) so teardown can restore the
    prior value. A stored op written under a bundle table's earlier name
    loads as the current name.

    Since: v1.0.0
    """

    model_config = _FORBID

    kind: Literal["create", "modify", "delete"] = Field(description="What the op does.")
    table: MergeTable = Field(description="The kind of object the op acts on.")
    key: str = Field(
        description=(
            "Identifies the object within its table, such as `Ethernet0`, `3`, `3|Ethernet64` "
            "or `Vlan3`; a `qos` key is driver-owned."
        )
    )
    before: str | None = Field(
        default=None, description="The prior value, recorded so teardown can restore it."
    )
    after: str = Field(description="The value the op leaves.")

    @field_validator("table", mode="before")
    @classmethod
    def _read_pre_rename_table(cls, value: Any) -> Any:
        # Reads deployments recorded before the bundle tables lost the
        # PortChannel name (spec section 6): a stored applied_ops record
        # still says "portchannel*" and must load for destroy and drift.
        return _PRE_RENAME_TABLES.get(value, value) if isinstance(value, str) else value


class StateConflict(BaseModel):
    """A difference the planner will not resolve on its own.

    `object` has the `live` value where the spec wants `desired`; the
    deploy reports it instead of changing it.

    Since: v1.0.0
    """

    model_config = _FORBID

    node: str = Field(description="Node the difference is on.")
    object: str = Field(description="The object that differs, in words.")
    live: str = Field(description="Its value on the device.")
    desired: str = Field(description="The value the spec wants.")

    def render(self) -> str:
        """One report line naming the node, the object and both values."""
        return f"  ~ {self.node}: {self.object}  live={self.live}  desired={self.desired}"


class StateDiff(BaseModel):
    """The planned operations and the conflicts between live and desired state.

    A diff with no ops and no conflicts means the node already matches. Ops
    are applied in the order listed; conflicts are reported to the operator.

    Since: v1.0.0
    """

    model_config = _FORBID

    ops: list[MergeOp] = Field(default=[], description="Operations that bring the node in line.")
    conflicts: list[StateConflict] = Field(
        default=[], description="Differences the planner leaves to the operator."
    )

    def is_empty(self) -> bool:
        """True when there is nothing to do and nothing in conflict."""
        return not self.ops and not self.conflicts
