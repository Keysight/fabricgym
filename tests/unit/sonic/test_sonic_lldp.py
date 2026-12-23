"""Unit tests for SONiCDriver.discover_peer_topology and PeerInfo parsing."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

from fabricgym._infrastructure.fabric.nos_adapter import PeerInfo
from fabricgym.sonic.driver import SONiCDriver


def _fake_executor(stdout: str) -> MagicMock:
    executor = MagicMock()
    result = MagicMock()
    result.stdout = stdout
    executor.execute_single.return_value = result
    return executor


# Synthetic spine-a-shaped output (matches captured shape: list of single-key dicts).
SPINE_A_LLDP = {
    "lldp": {
        "interface": [
            {
                "Ethernet96": {
                    "chassis": {
                        "leaf-b": {
                            "id": {"type": "mac", "value": "aa:bb:cc:00:00:01"},
                        }
                    },
                    "port": {
                        "id": {"type": "local", "value": "Ethernet96"},
                        "descr": "Ethernet96",
                    },
                }
            },
            {
                "eth0": {
                    "chassis": {
                        "UPSTREAM-SW.test.local": {
                            "id": {"type": "mac", "value": "aa:bb:cc:00:00:99"},
                        }
                    },
                    "port": {
                        "id": {"type": "ifname", "value": "Gi1/0/43"},
                        "descr": "Management port",
                    },
                }
            },
        ]
    }
}


class TestSONiCDiscoverPeerTopology:
    def test_local_subtype_value_used_as_port_name(self):
        executor = _fake_executor(json.dumps(SPINE_A_LLDP))
        peers = SONiCDriver().discover_peer_topology(executor)
        assert "Ethernet96" in peers
        assert peers["Ethernet96"] == PeerInfo(
            sysname="leaf-b",
            port_id="Ethernet96",
            port_id_subtype="local",
            port_description="Ethernet96",
        )

    def test_ifname_subtype_value_used_as_port_name(self):
        executor = _fake_executor(json.dumps(SPINE_A_LLDP))
        peers = SONiCDriver().discover_peer_topology(executor)
        assert "eth0" in peers
        assert peers["eth0"].port_id == "Gi1/0/43"
        assert peers["eth0"].port_id_subtype == "ifname"

    def test_sysname_first_label_lowercased(self):
        executor = _fake_executor(json.dumps(SPINE_A_LLDP))
        peers = SONiCDriver().discover_peer_topology(executor)
        # 'UPSTREAM-SW.test.local' should become 'upstream-sw'
        assert peers["eth0"].sysname == "upstream-sw"

    def test_mac_subtype_returns_peer_unchanged(self):
        """The adapter is permissive — mac-typed peers are returned with their MAC value as port_id.
        The caller (cable_discovery / drift check) decides whether a mac-typed peer is an error."""
        bad = {
            "lldp": {
                "interface": [
                    {
                        "Ethernet0": {
                            "chassis": {"host-a": {"id": {"type": "mac", "value": "aa:bb"}}},
                            "port": {
                                "id": {"type": "mac", "value": "02:00:00:00:00:0a"},
                                "descr": "enp29s0f0np0",
                            },
                        }
                    }
                ]
            }
        }
        executor = _fake_executor(json.dumps(bad))
        peers = SONiCDriver().discover_peer_topology(executor)
        assert peers["Ethernet0"] == PeerInfo(
            sysname="host-a",
            port_id="02:00:00:00:00:0a",
            port_id_subtype="mac",
            port_description="enp29s0f0np0",
        )

    def test_dict_shape_interface_supported(self):
        """Some lldpd versions emit `interface` as a dict instead of a list of single-key dicts."""
        dict_shape = {
            "lldp": {
                "interface": {
                    "Ethernet96": {
                        "chassis": {
                            "leaf-b": {"id": {"type": "mac", "value": "aa:bb:cc:00:00:01"}}
                        },
                        "port": {
                            "id": {"type": "local", "value": "Ethernet96"},
                            "descr": "Ethernet96",
                        },
                    }
                }
            }
        }
        executor = _fake_executor(json.dumps(dict_shape))
        peers = SONiCDriver().discover_peer_topology(executor)
        assert peers["Ethernet96"].sysname == "leaf-b"

    def test_empty_lldp_returns_empty(self):
        executor = _fake_executor(json.dumps({"lldp": {}}))
        peers = SONiCDriver().discover_peer_topology(executor)
        assert peers == {}

    def test_missing_lldp_key_returns_empty(self):
        executor = _fake_executor(json.dumps({}))
        peers = SONiCDriver().discover_peer_topology(executor)
        assert peers == {}

    def test_empty_output_returns_empty(self):
        executor = _fake_executor("")
        peers = SONiCDriver().discover_peer_topology(executor)
        assert peers == {}


class TestDiscoverPortAliases:
    def test_maps_each_ports_alias_to_its_interface_name(self):
        port_table = {
            "Ethernet0": {"alias": "fortyGigE0/0", "lanes": "25,26,27,28"},
            "Ethernet4": {"alias": "fortyGigE0/4", "lanes": "29,30,31,32"},
            "Ethernet8": {"lanes": "33,34,35,36"},  # no alias: nothing to translate
        }
        executor = _fake_executor(json.dumps(port_table))

        aliases = SONiCDriver().discover_port_aliases(executor)

        assert aliases == {"fortyGigE0/0": "Ethernet0", "fortyGigE0/4": "Ethernet4"}
        assert "PORT" in executor.execute_single.call_args.args[0]

    def test_empty_output_means_no_aliases(self):
        assert SONiCDriver().discover_port_aliases(_fake_executor("")) == {}
