"""Tests for the GnmiConfig pydantic model."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from fabricgym._domain.fabric.gnmi import GnmiConfig, GnmiTlsMode


def test_gnmi_tls_mode_string_values():
    """Enum values must match the strings used in topology yamls."""
    assert GnmiTlsMode.INSECURE.value == "insecure"
    assert GnmiTlsMode.SKIP_VERIFY.value == "skip-verify"
    assert GnmiTlsMode.MTLS_SKIP_VERIFY.value == "mtls-skip-verify"
    assert GnmiTlsMode.MTLS_VERIFY.value == "mtls-verify"


def test_gnmi_config_defaults_to_insecure():
    cfg = GnmiConfig(port=50051)
    assert cfg.port == 50051
    assert cfg.tls_mode == GnmiTlsMode.INSECURE
    assert cfg.credential_ref is None


def test_gnmi_config_with_mtls_fields():
    cfg = GnmiConfig(
        port=50051,
        tls_mode=GnmiTlsMode.MTLS_SKIP_VERIFY,
        credential_ref="lab-mtls",
    )
    assert cfg.tls_mode == GnmiTlsMode.MTLS_SKIP_VERIFY
    assert cfg.credential_ref == "lab-mtls"


def test_gnmi_config_port_required():
    with pytest.raises(ValidationError):
        GnmiConfig()  # type: ignore[call-arg]


def test_gnmi_config_rejects_unknown_fields():
    """Typos like `credentials_ref` (extra `s`) must fail loudly.

    Pydantic's default behavior silently drops unknown fields, which
    masked an early lab inventory typo: `credentials_ref` was
    ignored and `credential_ref` defaulted to None, surfacing as a
    misleading "tls_mode=mtls-skip-verify requires credential_ref"
    error way downstream at the resolver.
    """
    with pytest.raises(ValidationError, match="credentials_ref"):
        GnmiConfig.model_validate(
            {
                "port": 50051,
                "tls_mode": "mtls-skip-verify",
                "credentials_ref": "lab-mtls",  # typo: should be credential_ref
            }
        )


def test_gnmi_config_round_trips_through_dict():
    """Pydantic dict round-trip preserves the enum string value."""
    cfg = GnmiConfig(port=50051, tls_mode=GnmiTlsMode.MTLS_VERIFY, credential_ref="x")
    raw = cfg.model_dump(mode="json")
    assert raw == {"port": 50051, "tls_mode": "mtls-verify", "credential_ref": "x"}
    restored = GnmiConfig.model_validate(raw)
    assert restored == cfg
