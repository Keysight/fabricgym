"""Fixtures shared by the telemetry unit tests."""

from __future__ import annotations

import pytest

# A kind that answers gNMI Get only. No shipped kind does since sonic-vm
# subscribes, so the polling path is exercised through this test-only kind.
GET_ONLY_KIND = "getonly-vs"


@pytest.fixture(autouse=True)
def _get_only_kind(monkeypatch):
    from fabricgym._infrastructure.telemetry import gnmi_profile

    monkeypatch.setitem(
        gnmi_profile.CORE_PROFILES,
        GET_ONLY_KIND,
        gnmi_profile.GnmiProfile(label="Get-only", port=8080, subscribe=False),
    )
