"""Build-time note when declared link IPs land on a `source: none` platform.

A fabric can declare per-link IPs (e.g. preserved by `fabric import`), but a
`source: none` platform (physical-l2) never configures L3 — endpoints own
their addressing at run time. The build must say so instead of letting the
deploy stage discard the declared addressing silently.
"""

from __future__ import annotations

from fabricgym._cli.fabric import _unmanaged_addressing_note
from fabricgym._domain.fabric.platform import AddressingConfig, PlatformMapping
from tests.platform_helpers import ROLE_DEFAULTS


def _platform(source):
    kwargs = {}
    if source == "allocate":
        kwargs = {
            "fabric_base": "10.0.0.0/16",
            "host_base": "10.1.0.0/16",
        }
    return PlatformMapping(
        role_defaults=ROLE_DEFAULTS,
        name="test-platform",
        addressing=AddressingConfig(source=source, **kwargs),
        kind_mappings={},
    )


def test_declared_ips_on_source_none_platform_get_a_note():
    note = _unmanaged_addressing_note([object()] * 32, _platform("none"), "physical-l2")
    assert note is not None
    assert "32 declared link IP(s)" in note
    assert "physical-l2" in note
    assert "will not configure" in note


def test_no_note_without_declared_ips():
    assert _unmanaged_addressing_note([], _platform("none"), "physical-l2") is None


def test_no_note_on_managed_platform():
    assert _unmanaged_addressing_note([object()], _platform("allocate"), "containerlab") is None
