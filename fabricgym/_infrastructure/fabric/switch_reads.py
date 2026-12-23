"""Switch reads: the NOS-neutral values a methodology reads from a node, and the default driver methods."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from fabricgym._infrastructure.fabric.nos_adapter import NotSupportedByDriver

if TYPE_CHECKING:
    from fabricgym._infrastructure.fabric.nos_adapter import NodeSession


EcnMarking = dict[str, Any]
"""A driver's opaque, JSON-serialisable record of one queue's ECN marking.

A driver's `ecn_marking` returns one per port (None when the queue has no
marking configured) and `restore_ecn_marking` takes them back. Core stores and
returns it without reading inside.

Since: v1.0.0
"""


@dataclass(frozen=True)
class PortState:
    """Administrative and operational state of one port, as read now.

    A driver's `oper_state` returns one per port asked.

    Since: v1.0.0
    """

    port: str
    """Port name as the NOS spells it."""
    admin_up: bool
    """True when the port is configured up."""
    oper_up: bool
    """True when the link is up."""


@dataclass(frozen=True)
class AdminChange:
    """One port's admin-state change, with when the device finished it.

    A driver's `set_admin_state` returns one per port asked, also for a port
    already in the requested state. The change is not persisted across a reboot.

    Since: v1.0.0
    """

    port: str
    """Port name as the NOS spells it."""
    completed_at: datetime
    """When the change completed, timezone-aware (UTC)."""


@dataclass(frozen=True)
class OctetReading:
    """One port's transmit octet counter and when the device was read.

    A driver's `tx_octets` returns one per port asked; two readings of one port give its rate.

    Since: v1.0.0
    """

    port: str
    """Port name as the NOS spells it."""
    tx_octets: int
    """Transmit octets since the counter was last cleared."""
    read_at: datetime
    """When the device was read, timezone-aware (UTC)."""


@dataclass(frozen=True)
class CounterPollIntervals:
    """Configured polling interval of each counter group, in milliseconds.

    A driver's `counter_poll_intervals` returns it. A group that is not polled is None.

    Since: v1.0.0
    """

    port_ms: int | None
    """Port counters' interval in ms; None when the group is not polled."""
    queue_watermark_ms: int | None
    """Queue watermark interval in ms; None when the group is not polled."""
    pg_watermark_ms: int | None
    """Priority-group watermark interval in ms; None when the group is not polled."""


@dataclass(frozen=True)
class BgpSession:
    """One BGP session as the device reports it.

    A driver's `routing_summary` lists one per session.

    Since: v1.0.0
    """

    peer: str
    """The neighbor's address."""
    state: str
    """Session state as the NOS reports it, such as `Established`."""


@dataclass(frozen=True)
class RoutingSummary:
    """BGP sessions plus the installed next-hop count of each asked prefix.

    A driver's `routing_summary` returns it.

    Since: v1.0.0
    """

    sessions: tuple[BgpSession, ...]
    """Every BGP session on the node."""
    installed_next_hops: Mapping[str, int]
    """For each prefix asked about, the number of next hops installed in the
    routing table (0 when the prefix is absent)."""


@dataclass(frozen=True)
class PortMtu:
    """One port's IP MTU and the largest frame it forwards.

    A driver's `port_mtus` returns one per port asked. The two sizes differ on some NOSes, so a check reads the one that limits traffic.

    Since: v1.0.0
    """

    port: str
    """Port name as the NOS spells it."""
    ip_mtu: int | None
    """The IP MTU in bytes; None when the port has none."""
    max_frame: int | None
    """The largest frame the port forwards, in bytes; None when unknown."""


@dataclass(frozen=True)
class NtpStatus:
    """Whether the node's clock follows an NTP server.

    A driver's `ntp_synced` returns it.

    Since: v1.0.0
    """

    synced: bool
    """True when a selected NTP peer with stratum below 16 disciplines the clock."""
    offset_ms: float | None
    """Current offset from that peer in ms; None when not synced."""


class SwitchReadsDefault:
    """Default switch-read methods for a driver: each raises `NotSupportedByDriver`.

    A driver inherits it and overrides the reads its NOS can answer. A check
    that calls an unanswered read reports the missing support as a problem
    instead of crashing.

    Since: v1.0.0
    """

    def set_admin_state(
        self, session: NodeSession, ports: list[str], up: bool
    ) -> list[AdminChange]:
        """Set the admin state of several ports of one node in one device operation.

        One operation, so setting K ports at once has no per-port skew.

        Args:
            session: A session this driver opened.
            ports: Port names to change.
            up: True to bring them up, False to shut them down.

        Returns:
            One entry per port asked, with its completion time (UTC); a port
            already in the requested state still gets one. The change is not
            persisted across a reboot.
        """
        raise NotSupportedByDriver("set_admin_state")

    def oper_state(self, session: NodeSession, ports: list[str]) -> list[PortState]:
        """Read the admin and oper state of each port, now.

        Args:
            session: A session this driver opened.
            ports: Port names to read.
        """
        raise NotSupportedByDriver("oper_state")

    def bundles_of(self, session: NodeSession, ports: list[str]) -> dict[str, list[str]]:
        """Read the bundles that contain any of *ports*, with all their configured members.

        A member that has left the bundle's protocol is still listed, because
        this reads the configuration. A port in no bundle is absent from the result.

        Args:
            session: A session this driver opened.
            ports: Port names to look up.

        Returns:
            Bundle name to every member port, sorted by `port_number`.

        Since: v1.0.0
        """
        raise NotSupportedByDriver("bundles_of")

    def ecn_marking(
        self, session: NodeSession, ports: list[str], queue: int
    ) -> dict[str, EcnMarking | None]:
        """Read how each port's *queue* is configured to mark ECN.

        Args:
            session: A session this driver opened.
            ports: Port names to read.
            queue: The queue number.

        Returns:
            One entry per port asked: the driver's opaque record, or None when
            the queue has no marking configured. Hand it back to
            `restore_ecn_marking`.

        Since: v1.0.0
        """
        raise NotSupportedByDriver("ecn_marking")

    def set_ecn_mark_all(self, session: NodeSession, ports: list[str], queue: int) -> None:
        """Make *queue* of each port mark every ECN-capable packet, without dropping.

        Not persisted across a reboot. Undo it with `restore_ecn_marking` and the
        records `ecn_marking` returned before.

        Args:
            session: A session this driver opened.
            ports: Port names to change.
            queue: The queue number.

        Since: v1.0.0
        """
        raise NotSupportedByDriver("set_ecn_mark_all")

    def restore_ecn_marking(
        self,
        session: NodeSession,
        ports: list[str],
        queue: int,
        prior: Mapping[str, EcnMarking | None],
    ) -> None:
        """Put *queue* of each port back to the marking `ecn_marking` recorded.

        Safe to call again, and when nothing was changed.

        Args:
            session: A session this driver opened.
            ports: Port names to restore.
            queue: The queue number.
            prior: What `ecn_marking` returned for these ports.

        Since: v1.0.0
        """
        raise NotSupportedByDriver("restore_ecn_marking")

    def tx_octets(self, session: NodeSession, ports: list[str]) -> list[OctetReading]:
        """Read each port's transmit octet counter, now, with the device's read time (UTC).

        Args:
            session: A session this driver opened.
            ports: Port names to read.
        """
        raise NotSupportedByDriver("tx_octets")

    def counter_poll_intervals(self, session: NodeSession) -> CounterPollIntervals:
        """Read the configured polling interval of each counter group, in ms.

        The groups are port, queue watermark and priority-group watermark.

        Args:
            session: A session this driver opened.
        """
        raise NotSupportedByDriver("counter_poll_intervals")

    def routing_summary(self, session: NodeSession, prefixes: list[str]) -> RoutingSummary:
        """Read the BGP sessions, and for each prefix the installed next-hop count.

        The count is of next hops installed in the routing table, not the
        configured width (see `ecmp_width`).

        Args:
            session: A session this driver opened.
            prefixes: Prefixes whose installed next hops to count.
        """
        raise NotSupportedByDriver("routing_summary")

    def ecmp_width(self, session: NodeSession) -> int:
        """Read the configured maximum number of equal-cost paths (BGP maximum-paths).

        A precondition: what is configured, distinct from the installed
        next hops `routing_summary` reports.

        Args:
            session: A session this driver opened.
        """
        raise NotSupportedByDriver("ecmp_width")

    def port_mtus(self, session: NodeSession, ports: list[str]) -> list[PortMtu]:
        """Read each port's IP MTU and the largest frame it forwards.

        The frame size is what limits switched tester-facing ports; on some
        NOSes the IP MTU does not.

        Args:
            session: A session this driver opened.
            ports: Port names to read.
        """
        raise NotSupportedByDriver("port_mtus")

    def ntp_synced(self, session: NodeSession) -> NtpStatus:
        """Read whether an NTP server disciplines the clock, with the current offset.

        Synced means a selected peer with stratum below 16.

        Args:
            session: A session this driver opened.
        """
        raise NotSupportedByDriver("ntp_synced")
