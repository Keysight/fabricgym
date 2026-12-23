"""A NOS's gNMI telemetry profile, and the context its config builder receives.

Each NOS definition carries its profile as ``NosDefinition.telemetry``; core's
gNMI collector reads a kind's port, credentials, targets and builder from it,
and the build accepts a site ``gnmi:`` block only on a kind that has one.
``CORE_PROFILES`` holds the profiles core registers itself, for kinds that
have no NOS definition of their own.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fabricgym._domain.fabric.deployed import DeployedNode


class GnmiBuildContext:
    """What core gives a gNMI profile's config builder for one collector config.

    A builder (``GnmiProfile.build``) receives one alongside the devices it
    builds for. It resolves each device's connection, TLS settings and
    credentials the way core's own builders do, so a NOS's builder need not
    reach into core.

    Since: v1.0.0
    """

    config_error: type[Exception]
    """The error to raise for an invalid ``gnmi`` setting on a node; it is
    reported before the collector starts."""
    telemetry_error: type[Exception]
    """The error to raise when collection itself cannot be set up."""

    def __init__(
        self,
        *,
        resolve_connection: Callable[[DeployedNode], tuple[str, list[str]]],
        tls_fields: Callable[[DeployedNode], dict[str, Any]],
        stream_mode: Callable[[int], dict[str, str]],
        credentials: Callable[[DeployedNode], tuple[str, str]],
        outputs: Callable[[Sequence[str] | None], dict[str, Any]],
        config_error: type[Exception],
        telemetry_error: type[Exception],
    ) -> None:
        self._resolve_connection = resolve_connection
        self._tls_fields = tls_fields
        self._stream_mode = stream_mode
        self._credentials = credentials
        self._outputs = outputs
        self.config_error = config_error
        self.telemetry_error = telemetry_error

    def resolve_connection(self, node: DeployedNode) -> tuple[str, list[str]]:
        """The node's gNMI address (``host:port``) and the ``gnmic`` command-line
        TLS flags that reach it; raises ``config_error`` on a bad ``gnmi`` block."""
        return self._resolve_connection(node)

    def tls_fields(self, node: DeployedNode) -> dict[str, Any]:
        """The TLS keys to merge onto the node's collector target; empty for an
        insecure target."""
        return self._tls_fields(node)

    def stream_mode(self, sample_interval_s: int) -> dict[str, str]:
        """The mode keys of a stream subscription under the configured
        ``telemetry.gnmi_stream_mode``; ``sample_interval_s`` applies in
        ``sample`` mode only."""
        return self._stream_mode(sample_interval_s)

    def credentials(self, node: DeployedNode) -> tuple[str, str]:
        """The node's gNMI username and password."""
        return self._credentials(node)

    def outputs(self, event_processors: Sequence[str] | None = None) -> dict[str, Any]:
        """The config's ``outputs`` block: core's Prometheus output, which the
        exporter scrapes. ``event_processors`` names the config's ``processors``
        entries the output applies, in order; None applies none."""
        return self._outputs(event_processors)


@dataclass(frozen=True, eq=False)
class GnmiProfile:
    """How core's gNMI collector reaches and subscribes to one NOS.

    A NOS definition carries one as its ``telemetry``. A kind without a
    profile is not collected, and a site ``gnmi:`` block on a node of that
    kind fails the build.

    Example:
        ```python {.illustrative}
        from fabricgym.telemetry import GnmiProfile

        PROFILE = GnmiProfile(
            label="AcmeOS",
            port=57400,
            default_credentials={"acmeos": ("admin", "admin")},
        )
        ```

    Since: v1.0.0
    """

    label: str
    """The NOS's display name, used in messages about the profile."""
    port: int
    """The gNMI port a node listens on when its ``gnmi`` block names none."""
    subscribe: bool = True
    """True when the NOS supports gNMI Subscribe; False drives it with
    periodic Get requests instead."""
    default_credentials: Mapping[str, tuple[str, str]] = field(default_factory=dict)
    """Username and password by kind or alias, used when the run supplies
    none; a kind not listed uses ``admin``/``admin``."""
    prefix_target: str | None = None
    """The gNMI prefix target core's own builders use, for a NOS that rejects
    a request without one: the generic builder puts it on its subscriptions,
    and the polling builder on each target's Get requests. A profile's own
    builder ignores it."""
    prefix_targets: frozenset[str] = frozenset()
    """Every prefix target the profile's subscriptions use. The collector
    labels series with them, so the exporter and reports know them for
    target names rather than device names."""
    min_sample_interval_s: int | None = None
    """The shortest sample interval the NOS's gNMI server accepts, in
    seconds; None means no minimum beyond core's default."""
    startup_wait_s: Mapping[str, int] = field(default_factory=dict)
    """Seconds to keep retrying the first gNMI request, by kind or alias,
    for a NOS whose gNMI service starts late; a kind not listed fails fast."""
    supports_mtls: bool = False
    """True when the profile's builder can use a node's mutual-TLS settings;
    otherwise an mTLS ``gnmi`` block is refused."""
    build: Callable[[list[DeployedNode], GnmiBuildContext], dict[str, Any]] | None = None
    """Builds the collector config for the devices, or None for core's
    generic OpenConfig subscribe builder. A profile with its own builder
    cannot share a collector config with another profile."""


# Kinds that core collects from but no NOS definition serves yet: they use
# core's generic OpenConfig builder until their NOS plugins exist (spec §7).
CORE_PROFILES: dict[str, GnmiProfile] = {
    "ceos": GnmiProfile(label="cEOS", port=6030, default_credentials={"ceos": ("admin", "admin")}),
    "nokia_srlinux": GnmiProfile(
        label="SR Linux",
        port=57400,
        default_credentials={"nokia_srlinux": ("admin", "NokiaSrl1!")},
    ),
}
