"""Pure pieces of the sonic-vm clab helpers (tests/clab/sonic_vm.py)."""

from __future__ import annotations

import pytest

from fabricgym._infrastructure.fabric.managed_ssh import SSHConnectFailure
from tests.clab.sonic_vm import bgp_converged, not_ready_on_error


def test_a_failed_command_inside_a_poll_is_not_ready_yet():
    def check():
        pytest.fail("leaf1: `show lldp table` exited 1")

    ok, detail = not_ready_on_error(check)()
    assert ok is False
    assert "show lldp table" in detail


def test_an_unreachable_switch_inside_a_poll_is_not_ready_yet():
    def check():
        raise SSHConnectFailure("192.0.2.1", 3, "connection refused")

    ok, detail = not_ready_on_error(check)()
    assert ok is False
    assert "192.0.2.1" in detail


def test_a_passing_check_passes_through():
    assert not_ready_on_error(lambda: (True, "fine"))() == (True, "fine")


@pytest.mark.parametrize(
    ("states", "expected", "converged"),
    [
        ({"10.0.0.1": "Established", "10.0.0.3": "Established"}, 2, True),
        ({"10.0.0.1": "Established"}, 2, False),  # a neighbor missing from the push
        ({"10.0.0.1": "Established", "10.0.0.3": "Active"}, 2, False),
        ({}, 2, False),
    ],
)
def test_bgp_converged_needs_every_expected_peer_established(states, expected, converged):
    assert bgp_converged(states, expected) is converged
