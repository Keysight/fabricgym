"""NOSAdapter protocol and adapter registry."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel, Field

from fabricgym._domain.fabric.desired import LiveNodeState, MergeOp, NodeDesiredState, StateDiff

if TYPE_CHECKING:
    from collections.abc import Mapping

    from fabricgym._domain.fabric.credentials import Credential
    from fabricgym._infrastructure.fabric.attestation import AttestationResult
    from fabricgym._infrastructure.fabric.nos_registry import DriverCapabilities
    from fabricgym._infrastructure.fabric.switch_reads import (
        AdminChange,
        CounterPollIntervals,
        EcnMarking,
        NtpStatus,
        OctetReading,
        PortMtu,
        PortState,
        RoutingSummary,
    )


class PeerInfo(BaseModel):
    """LLDP-discovered information about an immediate neighbor on one local interface.

    `sysname` is normalized to the first DNS label, lowercased, so it can be matched
    against `PhysicalInventory` node keys (which follow the same convention).

    Since: v1.0.0
    """

    sysname: str = Field(description="The neighbor's system name, first DNS label, lowercased.")
    port_id: str = Field(description="The neighbor's port identifier, as it advertises it.")
    port_id_subtype: str = Field(
        description="LLDP subtype of `port_id`, such as `ifname` or `local`."
    )
    port_description: str | None = Field(
        default=None, description="The neighbor's port description, when it advertises one."
    )


class BgpIdentity(BaseModel):
    """Per-node BGP identity discovered from a live router.

    `topology adopt` records it so a later deploy reuses the router's own
    autonomous system number and router id. See
    docs/site/contributing/design/addressing.md#adopt-mechanics.

    Since: v1.0.0
    """

    asn: int = Field(description="The router's autonomous system number.")
    router_id: str = Field(description="The router id, as a dotted-quad string.")


class MergeCommandPlan(BaseModel):
    """NOS-native realization of a StateDiff: ordered shell commands plus an
    optional driver-owned payload.

    The payload is written and read only by the driver that produced the
    plan; core never inspects it.

    Since: v1.0.0
    """

    pre_commands: list[str] = Field(
        default=[], description="Commands run before `commands`, in order."
    )
    commands: list[str] = Field(default=[], description="The plan's commands, in order.")
    native: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Driver-owned payload the driver applies itself in `apply_plan`. "
            "Opaque to core: only the driver that produced the plan reads it."
        ),
    )
    save: bool = Field(
        default=True, description="True to persist the result across reboot once applied."
    )


class BgpdUnreachable(Exception):
    """Raised when bgpd is unreachable on a node — distinct from "no BGP
    configured" (which returns None). Triggers all-or-nothing failure of
    `topology adopt` rather than recording stale state.

    Since: v1.0.0
    """

    def __init__(self, node: str, stderr: str) -> None:
        self.node = node
        """Name of the node whose BGP daemon did not answer."""
        self.stderr = stderr
        """What the failed probe wrote to stderr."""
        super().__init__(f"bgpd unreachable on {node}: {stderr}")


class NotSupportedByDriver(Exception):
    """Raised when a driver cannot do or answer what core asked of it.

    It has two uses. For a deploy method core gates on the driver's
    `DriverCapabilities` or on the node having the object (bundles, strict
    convergence, QoS), core never calls it on a driver that lacks the
    feature, so seeing it there means a gate is missing. For a switch read
    (`oper_state`, `tx_octets`, `routing_summary` and the other read
    methods) it is the normal signal that the driver cannot answer on this
    node; checks that read the switch report it as a problem naming the
    method, rather than failing the run.

    Since: v1.0.0
    """

    def __init__(self, method: str) -> None:
        self.method = method
        """Name of the driver method that was called."""
        super().__init__(f"this driver does not support {method}")


class NodeSession(Protocol):
    """A driver-owned connection to one node.

    A driver opens it with `NOSAdapter.open_session` and receives it back as
    the `executor` argument of its own methods, so what it is stays the
    driver's choice: an SSH connection for some drivers, an HTTP client for
    others. Core hands it back to the driver's methods and closes it when the
    node is done.

    One exception, until the driver interface gains an `apply_routing`
    method: on a node whose deploy has routing templates (BGP and similar) or
    host routes, core pushes those rendered commands itself by calling
    `execute_batch(commands: list[str])` on the session. A driver for such a
    node must return a session that provides it, running each command in
    order and raising when the batch fails.

    Since: v1.0.0
    """

    def close(self) -> None:
        """Release the connection. Safe to call when none was ever opened."""
        ...


class NOSAdapter(Protocol):
    """Protocol for NOS-specific configuration adapters.

    Each adapter knows how to detect versions, discover interfaces,
    capture/restore configuration, and verify state for a specific
    network operating system.

    Since: v1.0.0
    """

    capabilities: DriverCapabilities
    """What the driver can do beyond the baseline; see `DriverCapabilities`."""

    def open_session(self, *, host: str, credential: Credential, vrf: str | None) -> NodeSession:
        """Open a session to one node; the driver decides what it is.

        Opening must not connect: a session may be created for a node that is
        never reached. Core passes the result back as the `executor` argument
        of this driver's other methods and calls `close` on it when done. On a
        node with routing templates or host routes the session must also
        provide `execute_batch(list[str])`; see `NodeSession`.

        Args:
            host: Address to dial.
            credential: The node's resolved login. A driver that cannot use
                the credential's type refuses it with an error.
            vrf: Management VRF the connection must run in; None for the
                default routing table.
        """
        ...

    def detect_version(self, executor: NodeSession) -> str:
        """Return the device's version text as the NOS reports it.

        What it returns is the driver's choice (a version banner, a
        release string). Only meaningful as input to `validate_version`.
        """
        ...

    def validate_version(self, detected: str, expected: str) -> list[str]:
        """Compare a detected version with the profile's expected version.

        Deploy logs each returned message as a warning; it does not stop.
        A driver decides what counts as a mismatch; one may report none.

        Args:
            detected: Output of `detect_version`.
            expected: The bound node's `nos_version`. Empty means no constraint.

        Returns:
            One message per mismatch; empty when the version is acceptable.
        """
        ...

    def discover_interfaces(self, executor: NodeSession) -> list[dict]:
        """List the device's data-plane interfaces.

        Each dict has `name` and, when the NOS shows them, `admin_state`
        and either `oper_state` or `mtu`. Only data-plane ports are listed.
        """
        ...

    def discover_all_interface_l3(self, executor: NodeSession) -> dict[str, tuple[str, int]]:
        """Return ``{interface_name: (ip, prefix_len)}`` for every L3 interface
        on the box, in a single round-trip. Adopt's per-node probe uses this
        rather than one SSH session per interface: session setup on switches
        commonly takes 1-3s, so 64 interfaces would be several minutes of pure
        connect overhead. Interfaces without an
        IPv4 address are simply absent from the dict (callers treat the lookup
        as ``None``).
        """
        ...

    def capture_interface_config(self, executor: NodeSession, interface: str) -> dict:
        """Snapshot one interface before deploy changes it.

        Returns a dict with `interface`, `ip` and `prefix_len` (None when
        unaddressed), `mtu` (0 when unknown) and `admin_state`. Deploy
        stores it in the deployed topology's stash.
        """
        ...

    def capture_global_config(self, executor: NodeSession) -> dict:
        """Snapshot node-wide settings before deploy; today only `ip_forward`.

        The value's type is the driver's choice; it is only restored by the
        same driver.
        """
        ...

    def wrap_session(self, commands: list[str]) -> list[str]:
        """Adapt a command list to the NOS's shell before it is sent.

        A driver may prefix privilege escalation or return the list
        unchanged.
        """
        ...

    def save_command(self) -> str | None:
        """Return the command that persists running config across reboot, or None if the NOS has none.

        Deploy runs it after applying changes.
        """
        ...

    def discover_peer_topology(self, executor: NodeSession) -> dict[str, PeerInfo]:
        """Return the LLDP neighbor on each local interface that has one.

        Keys are local interface names. Drift checks compare this with the
        bound topology's links.
        """
        ...

    def discover_port_aliases(self, executor: NodeSession) -> dict[str, str]:
        """Map each LLDP port id this device advertises that is not an interface
        name to the interface it names: ``{alias: interface}``.

        Neighbors report this device's ports by whatever it advertises, which
        on some platforms is an alias rather than the interface name;
        `fabric discover` and every deploy's drift check translate a
        neighbor's reported port through the far device's map before
        comparing it with interface names. A device that advertises
        interface names returns ``{}``.
        """
        ...

    def discover_bgp_identity(self, executor: NodeSession) -> BgpIdentity | None:
        """Read the per-node BGP identity (ASN + router-id) from the live router.

        Returns None if BGP is not configured. Raises BgpdUnreachable if bgpd
        cannot be contacted (vs. simply not configured).
        """
        ...

    def fetch_config_snapshot(self, executor: NodeSession) -> dict:
        """Return the full native config as a dict. Its shape is the driver's;
        core passes it back to the same driver."""
        ...

    def discover_desired_scope(
        self, executor: NodeSession, desired: NodeDesiredState
    ) -> LiveNodeState:
        """Scoped read of live state — never returns objects outside `desired`."""
        ...

    def plan_merge_commands(self, diff: StateDiff, desired: NodeDesiredState) -> MergeCommandPlan:
        """Translate a StateDiff into NOS-native commands and payload."""
        ...

    def render_replace_config(self, baseline: dict, desired: NodeDesiredState) -> dict:
        """Render a full replacement config from `baseline` + `desired`."""
        ...

    def plan_batches(self, plan: MergeCommandPlan) -> list[list[str]]:
        """The command batches `apply_plan` sends for `plan`, in order.

        Pure: no device is contacted. Destroy's dry run shows these strings,
        so `apply_plan` must send exactly them.

        Args:
            plan: A plan this driver produced.

        Returns:
            One list of commands per device round trip.
        """
        ...

    def apply_plan(self, session: NodeSession, plan: MergeCommandPlan) -> None:
        """Apply a plan this driver produced, including its `native` payload.

        Deploy's merge step and destroy's teardown both call this, so the two
        reach the device the same way.

        Args:
            session: A session this driver opened.
            plan: A plan from `plan_merge_commands` or `generate_teardown_commands`.
        """
        ...

    def apply_replace(self, session: NodeSession, document: dict[str, Any]) -> None:
        """Replace the node's whole config with `document` and make it live.

        Called only for drivers whose capabilities include strict
        convergence: deploy's strict fallback and destroy's baseline restore.
        Other drivers raise `NotSupportedByDriver`.

        Args:
            session: A session this driver opened.
            document: A full config, from `render_replace_config` or
                `fetch_config_snapshot`.
        """
        ...

    def generate_teardown_commands(
        self, applied_ops: list[MergeOp], baseline: dict
    ) -> MergeCommandPlan:
        """Undo `applied_ops`, restoring prior values recorded on forced modifies."""
        ...

    def scoped_diff(
        self, baseline: dict[str, Any], post: dict[str, Any], desired: NodeDesiredState
    ) -> tuple[list[str], list[str]]:
        """Compare two snapshots from `fetch_config_snapshot`, scoped by what
        `desired` owns.

        Destroy's round-trip check calls this for every node it verifies, so
        a driver without it raises `NotSupportedByDriver` and the check
        reports that node as failed.

        Args:
            baseline: The snapshot taken before the deploy.
            post: The snapshot taken after the teardown.
            desired: The desired state the deploy applied.

        Returns:
            ``(owned mismatches, unowned differences)``, one line each. An
            owned mismatch fails the check; the others are only reported.
        """
        ...

    def attest_owned(
        self, post: dict[str, Any], target: dict[str, Any], desired: NodeDesiredState
    ) -> AttestationResult:
        """Owned-scope attestation: compare the live snapshot with the intended
        config inside what `desired` owns.

        Called after a permissive deploy, only for drivers whose capabilities
        include strict convergence; other drivers raise `NotSupportedByDriver`.

        Args:
            post: The snapshot taken after the deploy applied.
            target: The intended config, from `render_replace_config`.
            desired: The desired state the deploy applied.

        Returns:
            An `owned`-scope result: owned mismatches fail it, other
            differences are informational.
        """
        ...

    def scope_from_snapshot(
        self, snapshot: dict[str, Any], desired: NodeDesiredState
    ) -> LiveNodeState:
        """Project a snapshot from `fetch_config_snapshot` down to what
        `desired` owns, as `discover_desired_scope` would read it live.

        Strict drift uses it to resolve bundle names against the snapshot it
        already fetched. Drivers without strict support raise
        `NotSupportedByDriver`.
        """
        ...

    def owned_snapshot_keys(self, desired: NodeDesiredState) -> set[str]:
        """The snapshot keys `desired` owns: the ownership set `scoped_diff`
        and `attest_owned` hold to an exact match. Drivers without strict
        support raise `NotSupportedByDriver`.

        Reserved for strict-attestation scope: core does not call it yet; it
        is kept so core can scope strict attestation itself later. A driver
        without strict support raises as above."""
        ...

    def qos_overlay(self, desired: NodeDesiredState) -> dict[str, dict[str, Any]] | None:
        """The QoS objects `desired.qos` asks for, as a flat ``{key: fields}``
        map core hands to the state diff unchanged.

        Returns None when `desired.qos` is None or the driver has no QoS
        support. Called once per node per plan, for every desired-state
        driver: a driver implements it even without QoS support, returning
        None rather than raising.
        """
        ...

    def counter_poll_overlay(self, desired: NodeDesiredState) -> dict[str, dict[str, Any]] | None:
        """The counter-polling objects `desired.counter_poll` asks for, as a
        flat ``{key: fields}`` map core hands to the state diff unchanged as
        the ``counter_poll`` table.

        Each resulting op journals the live fields as its `before`, and the
        driver's teardown writes them back. Returns None when
        `desired.counter_poll` is None or the driver sets no counter polling.
        Called once per node per plan, for every desired-state driver, as
        `qos_overlay` is: a driver implements it even without counter-polling
        support, returning None rather than raising.

        Since: v1.0.0
        """
        ...

    def discover_hostname(self, session: NodeSession) -> str:
        """The node's own hostname: first DNS label, lowercased.

        Deploy's drift check compares it with the bound host and destroy's
        ownership check with the recorded one, both before anything is
        changed. Drivers for devices whose hostname fabricgym never asks
        raise `NotSupportedByDriver`.
        """
        ...

    def counters_present(self, executor: NodeSession, ports: list[str]) -> bool:
        """True when the device's counter source has an entry for every port in
        `ports`, so a telemetry read of them will not come back empty."""
        ...

    def bundle_problems(self, executor: NodeSession, bundles: dict[str, list[str]]) -> list[str]:
        """One message per bundle in `bundles` (``{name: member ports}``) whose
        LACP is not up, naming its members not selected; empty when every
        bundle and member is up.

        Deploy polls this after every node is applied, only on nodes that
        have bundles. Kinds without bundles return ``[]``.
        """
        ...

    def bundle_name(self, members: list[str]) -> str:
        """The name a new bundle of `members` gets by default.

        Called only for nodes that have bundles. Drivers without bundle
        support raise `NotSupportedByDriver`.

        Args:
            members: The bundle's member interface names.

        Returns:
            The default bundle name, derived from the members.
        """
        ...

    def next_bundle_name(self, default: str, taken: set[str]) -> str:
        """The first bundle name at or after `default` that is not in `taken`.

        Called when the default name is already used on the node (live, or
        by another bundle chosen in the same run). Drivers without bundle
        support raise `NotSupportedByDriver`.

        Args:
            default: A name from `bundle_name`.
            taken: Bundle names already in use.

        Returns:
            A free name; the driver raises `ValueError` when its naming
            scheme is exhausted.
        """
        ...

    # -- switch reads (the meanings are on `SwitchReadsDefault`) --

    def set_admin_state(
        self, session: NodeSession, ports: list[str], up: bool
    ) -> list[AdminChange]:
        """Set several ports' admin state in one device operation, not persisted; one completion time per port asked."""
        ...

    def oper_state(self, session: NodeSession, ports: list[str]) -> list[PortState]:
        """Admin and oper state per port, read now."""
        ...

    def bundles_of(self, session: NodeSession, ports: list[str]) -> dict[str, list[str]]:
        """Bundles containing any of the ports, each with all its configured members."""
        ...

    def ecn_marking(
        self, session: NodeSession, ports: list[str], queue: int
    ) -> dict[str, EcnMarking | None]:
        """Each port's queue ECN marking as an opaque record, None when unconfigured."""
        ...

    def set_ecn_mark_all(self, session: NodeSession, ports: list[str], queue: int) -> None:
        """Make the queue of each port mark every ECN-capable packet."""
        ...

    def restore_ecn_marking(
        self,
        session: NodeSession,
        ports: list[str],
        queue: int,
        prior: Mapping[str, EcnMarking | None],
    ) -> None:
        """Put the queue of each port back to the recorded marking."""
        ...

    def tx_octets(self, session: NodeSession, ports: list[str]) -> list[OctetReading]:
        """Transmit octet counter per port, read now, with the device's read time."""
        ...

    def counter_poll_intervals(self, session: NodeSession) -> CounterPollIntervals:
        """Configured polling interval per counter group, in ms."""
        ...

    def routing_summary(self, session: NodeSession, prefixes: list[str]) -> RoutingSummary:
        """BGP sessions, and the installed next-hop count of each prefix."""
        ...

    def ecmp_width(self, session: NodeSession) -> int:
        """The configured maximum number of equal-cost paths."""
        ...

    def port_mtus(self, session: NodeSession, ports: list[str]) -> list[PortMtu]:
        """Per port, the IP MTU and the largest frame it forwards."""
        ...

    def ntp_synced(self, session: NodeSession) -> NtpStatus:
        """Whether an NTP server disciplines the clock, with the current offset."""
        ...


def get_adapter(kind: str) -> NOSAdapter:
    """Return a driver instance for the given NOS kind, resolved through the registry."""
    from fabricgym._infrastructure.fabric.nos_registry import (
        UnknownNosKind,
        default_nos_registry,
    )

    try:
        defn = default_nos_registry().definition_for_kind(kind)
    except UnknownNosKind as exc:
        raise UnknownNosKind(
            kind,
            exc.installed,
            f"No NOS adapter for kind '{kind}': it is not served by any installed "
            f"NOS plugin (installed: {', '.join(exc.installed) or 'none'})",
        ) from None
    if defn.driver is None:
        installed = sorted(d.kind for d in default_nos_registry().definitions() if d.driver)
        raise ValueError(f"No NOS adapter for kind '{kind}'. Available: {installed}")
    return defn.driver()
