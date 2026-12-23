"""Unit tests for per-host VRF discovery."""

from __future__ import annotations

from unittest.mock import MagicMock


def _executor_with_responses(*responses: str) -> MagicMock:
    """MagicMock executor whose execute_single returns the given stdouts in order."""
    executor = MagicMock()
    results = []
    for stdout in responses:
        result = MagicMock()
        result.stdout = stdout
        results.append(result)
    executor.execute_single.side_effect = results
    return executor


class TestProbeHostVrfs:
    def test_probe_returns_nic_to_vrf_map(self):
        from fabricgym._infrastructure.fabric.host_discovery import probe_host_vrfs

        link_json = (
            '[{"ifname":"lo"},'
            '{"ifname":"vrf-fab1","linkinfo":{"info_kind":"vrf"}},'
            '{"ifname":"enp79s0f1np1","master":"vrf-fab1"},'
            '{"ifname":"enp79s0f0np0","master":"vrf-fab2"}]'
        )
        executor = _executor_with_responses(link_json)

        vrf_map = probe_host_vrfs(executor)
        assert vrf_map == {
            "enp79s0f1np1": "vrf-fab1",
            "enp79s0f0np0": "vrf-fab2",
        }

    def test_skips_loopback(self):
        from fabricgym._infrastructure.fabric.host_discovery import probe_host_vrfs

        link_json = (
            '[{"ifname":"lo","master":"vrf-mgmt"},{"ifname":"enp29s0f0np0","master":"vrf-fab1"}]'
        )
        executor = _executor_with_responses(link_json)
        vrf_map = probe_host_vrfs(executor)
        assert "lo" not in vrf_map
        assert vrf_map == {"enp29s0f0np0": "vrf-fab1"}

    def test_only_recognises_vrf_prefixed_masters(self):
        """A non-VRF master (e.g. a bridge or bond) is not surfaced."""
        from fabricgym._infrastructure.fabric.host_discovery import probe_host_vrfs

        link_json = '[{"ifname":"enpA","master":"br0"},{"ifname":"enpB","master":"vrf-fab1"}]'
        executor = _executor_with_responses(link_json)
        vrf_map = probe_host_vrfs(executor)
        assert vrf_map == {"enpB": "vrf-fab1"}

    def test_nic_without_master_is_excluded(self):
        from fabricgym._infrastructure.fabric.host_discovery import probe_host_vrfs

        link_json = '[{"ifname":"enpA"},{"ifname":"enpB","master":"vrf-fab1"}]'
        executor = _executor_with_responses(link_json)
        vrf_map = probe_host_vrfs(executor)
        assert vrf_map == {"enpB": "vrf-fab1"}

    def test_empty_output_returns_empty_dict(self):
        from fabricgym._infrastructure.fabric.host_discovery import probe_host_vrfs

        executor = _executor_with_responses("")
        assert probe_host_vrfs(executor) == {}

    def test_single_default_ns_probe_no_per_nic_iteration(self):
        """The probe issues exactly one `ip link show` — no per-NIC iteration."""
        from fabricgym._infrastructure.fabric.host_discovery import probe_host_vrfs

        link_json = '[{"ifname":"enpA","master":"vrf-fab1"}]'
        executor = _executor_with_responses(link_json)
        probe_host_vrfs(executor)
        assert executor.execute_single.call_count == 1
