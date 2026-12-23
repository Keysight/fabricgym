"""Per-device gNMI connection config.

Threaded through `BoundNode.gnmi` / `DeployedNode.gnmi`. Consumed by the
gnmic adapter's resolver to choose port + TLS flags. When the field is
None on a node, the adapter falls back to the kind's gNMI profile's port
+ ``--insecure``.
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class GnmiTlsMode(str, Enum):
    """TLS mode for a gNMI connection: insecure, skip-verify, mtls-skip-verify, or mtls-verify.

    Since: v1.0.0
    """

    INSECURE = "insecure"
    """Plaintext gRPC, no TLS."""
    SKIP_VERIFY = "skip-verify"
    """TLS without checking the server certificate; no client certificate."""
    MTLS_SKIP_VERIFY = "mtls-skip-verify"
    """Mutual TLS: presents a client certificate but does not check the server's."""
    MTLS_VERIFY = "mtls-verify"
    """Mutual TLS with the server certificate checked against the credential's CA."""


class GnmiConfig(BaseModel):
    """Per-device gNMI **connection** config (port, TLS mode, credential ref) threaded through `BoundNode.gnmi` / `DeployedNode.gnmi`. Distinct from `telemetry.GnmicCollectorConfig`, which is the collector's own typed config covering *all* targets at once.

    The collector dials `DeployedNode.control_address` on `port`. A node with
    no `gnmi` falls back to its kind's default port over plaintext. The two
    mTLS modes need `credential_ref`; unknown keys are rejected so a typo
    fails at load.

    Since: v1.0.0
    """

    # extra='forbid' so typos like `credentials_ref` (extra `s`) fail loudly
    # at yaml load time instead of silently defaulting credential_ref to None
    # and then exploding at the resolver with a misleading "missing field" error.
    model_config = ConfigDict(extra="forbid")

    port: int = Field(description="TCP port of the device's gNMI server.")
    tls_mode: GnmiTlsMode = Field(
        default=GnmiTlsMode.INSECURE,
        description="Transport security for the connection; defaults to plaintext.",
    )
    credential_ref: str | None = Field(
        default=None,
        description=(
            "Name of a gnmi_mtls credential in the credential store holding the client "
            "certificate and key. Required for the mTLS modes; ignored otherwise."
        ),
    )
