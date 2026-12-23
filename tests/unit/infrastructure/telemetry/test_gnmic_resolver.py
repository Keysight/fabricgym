"""Tests for `_resolve_gnmi_connection` — the single source of truth for
how a DeployedNode maps to a (host:port, gnmic-flags) pair.

The Get path and the Subscribe path both consume this resolver.
"""

from __future__ import annotations

import pytest

from fabricgym._domain.fabric.credentials import (
    CredentialStore,
    GnmiMtlsCredential,
    PasswordCredential,
)
from fabricgym._domain.fabric.deployed import DeployedNode, ExecutorConfig
from fabricgym._domain.fabric.gnmi import GnmiConfig, GnmiTlsMode
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.telemetry.gnmic import (
    GnmiConfigError,
    _resolve_gnmi_connection,
)


def _node(kind: str = "sonic", gnmi: GnmiConfig | None = None) -> DeployedNode:
    return DeployedNode(
        name="sw1",
        role=NodeRole.LEAF,
        tier=0,
        profile="p",
        kind=kind,
        nos_version="20241211",
        fabric_ip=None,
        control_address="192.0.2.10",
        interfaces=[],
        executor=ExecutorConfig(type="ssh"),
        gnmi=gnmi,
    )


def _store(**creds) -> CredentialStore:
    return CredentialStore(creds)


def test_resolver_falls_back_to_kind_defaults_when_gnmi_unset():
    addr, flags = _resolve_gnmi_connection(_node(), credential_store=None)
    assert addr == "192.0.2.10:8080"
    assert flags == ["--insecure"]


def test_resolver_uses_explicit_port_in_insecure_mode():
    n = _node(gnmi=GnmiConfig(port=12345, tls_mode=GnmiTlsMode.INSECURE))
    addr, flags = _resolve_gnmi_connection(n, credential_store=None)
    assert addr == "192.0.2.10:12345"
    assert flags == ["--insecure"]


def test_resolver_skip_verify_mode():
    n = _node(gnmi=GnmiConfig(port=50051, tls_mode=GnmiTlsMode.SKIP_VERIFY))
    addr, flags = _resolve_gnmi_connection(n, credential_store=None)
    assert addr == "192.0.2.10:50051"
    assert flags == ["--skip-verify"]


def test_resolver_mtls_skip_verify_mode():
    store = _store(
        lab=GnmiMtlsCredential(
            client_cert_path="/etc/lab/c.cer",
            client_key_path="/etc/lab/c.key",
        )
    )
    n = _node(
        gnmi=GnmiConfig(
            port=50051,
            tls_mode=GnmiTlsMode.MTLS_SKIP_VERIFY,
            credential_ref="lab",
        )
    )
    addr, flags = _resolve_gnmi_connection(n, credential_store=store)
    assert addr == "192.0.2.10:50051"
    assert flags == [
        "--tls-cert",
        "/etc/lab/c.cer",
        "--tls-key",
        "/etc/lab/c.key",
        "--skip-verify",
    ]


def test_resolver_mtls_verify_mode():
    store = _store(
        lab=GnmiMtlsCredential(
            client_cert_path="/etc/lab/c.cer",
            client_key_path="/etc/lab/c.key",
            ca_cert_path="/etc/lab/ca.cer",
        )
    )
    n = _node(
        gnmi=GnmiConfig(
            port=50051,
            tls_mode=GnmiTlsMode.MTLS_VERIFY,
            credential_ref="lab",
        )
    )
    addr, flags = _resolve_gnmi_connection(n, credential_store=store)
    assert addr == "192.0.2.10:50051"
    assert flags == [
        "--tls-cert",
        "/etc/lab/c.cer",
        "--tls-key",
        "/etc/lab/c.key",
        "--tls-ca",
        "/etc/lab/ca.cer",
    ]


def test_resolver_raises_when_mtls_without_credential_ref():
    n = _node(gnmi=GnmiConfig(port=50051, tls_mode=GnmiTlsMode.MTLS_SKIP_VERIFY))
    with pytest.raises(GnmiConfigError, match="credential_ref"):
        _resolve_gnmi_connection(n, credential_store=None)


def test_resolver_raises_when_credential_ref_not_in_store():
    n = _node(
        gnmi=GnmiConfig(
            port=50051,
            tls_mode=GnmiTlsMode.MTLS_SKIP_VERIFY,
            credential_ref="missing",
        )
    )
    with pytest.raises(GnmiConfigError, match="missing"):
        _resolve_gnmi_connection(n, credential_store=_store())


def test_resolver_raises_when_credential_is_wrong_type():
    store = _store(
        sshcred=PasswordCredential(username="a", password="b"),
    )
    n = _node(
        gnmi=GnmiConfig(
            port=50051,
            tls_mode=GnmiTlsMode.MTLS_SKIP_VERIFY,
            credential_ref="sshcred",
        )
    )
    with pytest.raises(GnmiConfigError, match="gnmi_mtls"):
        _resolve_gnmi_connection(n, credential_store=store)


def test_resolver_raises_when_mtls_verify_missing_ca():
    store = _store(
        lab=GnmiMtlsCredential(
            client_cert_path="/etc/lab/c.cer",
            client_key_path="/etc/lab/c.key",
        )
    )
    n = _node(
        gnmi=GnmiConfig(
            port=50051,
            tls_mode=GnmiTlsMode.MTLS_VERIFY,
            credential_ref="lab",
        )
    )
    with pytest.raises(GnmiConfigError, match="ca_cert_path"):
        _resolve_gnmi_connection(n, credential_store=store)


def test_resolver_raises_when_kind_unknown_and_no_gnmi_config():
    """An unguarded per-kind port lookup would have
    raised a bare ``KeyError`` if a non-gNMI kind (e.g. ``linux``) reached
    the resolver with ``gnmi=None``. The resolver instead raises
    ``GnmiConfigError`` so the orchestrator's `gnmic_start_failed` error log
    and the resulting ``TelemetryError`` surface an actionable hint.
    """
    n = _node(kind="linux")  # no gNMI profile
    with pytest.raises(GnmiConfigError, match="not gNMI-capable"):
        _resolve_gnmi_connection(n, credential_store=None)
