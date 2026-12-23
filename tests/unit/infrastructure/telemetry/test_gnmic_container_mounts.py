"""Tests for `_gnmic_container_mounts` — converts mTLS credentials into
`-v host_path:container_path:ro` argv pairs for `docker run`."""

from __future__ import annotations

import pytest

from fabricgym._domain.fabric.credentials import CredentialStore, GnmiMtlsCredential
from fabricgym._domain.fabric.deployed import DeployedNode, ExecutorConfig
from fabricgym._domain.fabric.gnmi import GnmiConfig, GnmiTlsMode
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.telemetry.gnmic import (
    GnmiConfigError,
    _gnmic_container_mounts,
)


def _node(name: str, gnmi: GnmiConfig | None) -> DeployedNode:
    return DeployedNode(
        name=name,
        role=NodeRole.LEAF,
        tier=0,
        profile="p",
        kind="sonic",
        nos_version="20241211",
        fabric_ip=None,
        control_address=f"192.0.2.{abs(hash(name)) % 200 + 10}",
        interfaces=[],
        executor=ExecutorConfig(type="ssh"),
        gnmi=gnmi,
    )


def test_no_mounts_when_no_device_uses_mtls():
    nodes = [_node("sw1", None), _node("sw2", GnmiConfig(port=50051))]
    assert _gnmic_container_mounts(nodes, credential_store=None) == []


def test_two_mounts_for_mtls_skip_verify():
    store = CredentialStore(
        {
            "lab": GnmiMtlsCredential(
                client_cert_path="/host/c.cer",
                client_key_path="/host/c.key",
            )
        }
    )
    nodes = [
        _node(
            "sw1",
            GnmiConfig(
                port=50051,
                tls_mode=GnmiTlsMode.MTLS_SKIP_VERIFY,
                credential_ref="lab",
            ),
        )
    ]
    mounts = _gnmic_container_mounts(nodes, credential_store=store)
    assert mounts == [
        "-v",
        "/host/c.cer:/etc/fabricgym/gnmi-certs/sw1/client.cer:ro",
        "-v",
        "/host/c.key:/etc/fabricgym/gnmi-certs/sw1/client.key:ro",
    ]


def test_three_mounts_for_mtls_verify():
    store = CredentialStore(
        {
            "lab": GnmiMtlsCredential(
                client_cert_path="/host/c.cer",
                client_key_path="/host/c.key",
                ca_cert_path="/host/ca.cer",
            )
        }
    )
    nodes = [
        _node(
            "sw1",
            GnmiConfig(
                port=50051,
                tls_mode=GnmiTlsMode.MTLS_VERIFY,
                credential_ref="lab",
            ),
        )
    ]
    mounts = _gnmic_container_mounts(nodes, credential_store=store)
    assert mounts == [
        "-v",
        "/host/c.cer:/etc/fabricgym/gnmi-certs/sw1/client.cer:ro",
        "-v",
        "/host/c.key:/etc/fabricgym/gnmi-certs/sw1/client.key:ro",
        "-v",
        "/host/ca.cer:/etc/fabricgym/gnmi-certs/sw1/ca.cer:ro",
    ]


def test_distinct_per_node_paths_when_credentials_shared():
    """Two nodes sharing one credential get two distinct container mount paths.

    The container-internal path is namespaced by node name, so the same
    host path is mounted twice into different container paths — Docker
    accepts this and the gnmic config references the right per-node paths.
    """
    store = CredentialStore(
        {
            "lab": GnmiMtlsCredential(
                client_cert_path="/host/c.cer",
                client_key_path="/host/c.key",
            )
        }
    )
    nodes = [
        _node(
            "sw1",
            GnmiConfig(
                port=50051,
                tls_mode=GnmiTlsMode.MTLS_SKIP_VERIFY,
                credential_ref="lab",
            ),
        ),
        _node(
            "sw2",
            GnmiConfig(
                port=50051,
                tls_mode=GnmiTlsMode.MTLS_SKIP_VERIFY,
                credential_ref="lab",
            ),
        ),
    ]
    mounts = _gnmic_container_mounts(nodes, credential_store=store)
    # The list-form is `-v src:dst:ro` repeated; the dst should differ per node.
    dsts = [m.split(":", 2)[1] for m in mounts if m != "-v"]
    assert any("/etc/fabricgym/gnmi-certs/sw1/" in d for d in dsts)
    assert any("/etc/fabricgym/gnmi-certs/sw2/" in d for d in dsts)


def test_raises_on_bad_credential_ref():
    nodes = [
        _node(
            "sw1",
            GnmiConfig(
                port=50051,
                tls_mode=GnmiTlsMode.MTLS_SKIP_VERIFY,
                credential_ref="missing",
            ),
        )
    ]
    with pytest.raises(GnmiConfigError):
        _gnmic_container_mounts(nodes, credential_store=CredentialStore({}))
