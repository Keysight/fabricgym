"""Unit tests for the wrap_with_vrf / wrap_with_isolation helpers."""

from __future__ import annotations

from fabricgym._utils.exec_wrap import wrap_with_isolation, wrap_with_vrf


class TestWrapWithVrf:
    def test_returns_command_unchanged_when_vrf_is_none(self):
        assert wrap_with_vrf("hostname", None) == "hostname"

    def test_returns_command_unchanged_when_vrf_is_empty_string(self):
        assert wrap_with_vrf("hostname", "") == "hostname"

    def test_wraps_with_sudo_n_ip_vrf_exec_sh_c(self):
        result = wrap_with_vrf("lldpctl -f json", "vrf-fab1")
        assert result == "sudo -n ip vrf exec vrf-fab1 sh -c 'lldpctl -f json'"

    def test_pipes_run_inside_vrf(self):
        # Entire pipeline becomes one sh -c argument so the right side of the
        # pipe also sees the VRF's routing context.
        result = wrap_with_vrf("ip route | grep default", "vrf-fab7")
        assert result == "sudo -n ip vrf exec vrf-fab7 sh -c 'ip route | grep default'"


class TestWrapWithIsolation:
    def test_no_isolation_returns_command_unchanged(self):
        assert wrap_with_isolation("hostname", None) == "hostname"

    def test_vrf_uses_vrf_wrap(self):
        result = wrap_with_isolation("hostname", "vrf-fab1")
        assert result == "sudo -n ip vrf exec vrf-fab1 sh -c hostname"
