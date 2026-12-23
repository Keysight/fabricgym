from unittest.mock import MagicMock

from fabricgym._infrastructure.fabric.host_discovery import probe_host_interface_l3


class TestProbeHostInterfaceL3:
    def _executor_with(self, stdout: str):
        ex = MagicMock()
        r = MagicMock()
        r.stdout = stdout
        ex.execute_single.return_value = r
        return ex

    def test_default_ns_with_ipv4(self):
        out = '[{"ifname":"enp1s0","addr_info":[{"family":"inet","local":"32.0.1.1","prefixlen":24}]}]'
        ex = self._executor_with(out)
        result = probe_host_interface_l3(ex, iface="enp1s0")
        assert result == ("32.0.1.1", 24)
        # Probe issues a single bulk fetch (no per-iface argument); the
        # caller filters by ifname on the parsed JSON.
        ex.execute_single.assert_called_once_with("ip -j -4 addr show")

    def test_no_address(self):
        ex = self._executor_with('[{"ifname":"enp1s0","addr_info":[]}]')
        assert probe_host_interface_l3(ex, iface="enp1s0") is None

    def test_empty_output(self):
        ex = self._executor_with("")
        assert probe_host_interface_l3(ex, iface="enp1s0") is None
