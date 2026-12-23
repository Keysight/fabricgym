from unittest.mock import MagicMock

import pytest

from fabricgym._domain.fabric.bound import BoundInterface, BoundNode, BoundTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.fabric.adopt import AdoptProbeError, probe_all, probe_node
from fabricgym._infrastructure.fabric.nos_adapter import BgpIdentity


def _switch_node():
    return BoundNode(
        name="spine1",
        role=NodeRole.SPINE,
        tier=1,
        profile="sonic-spine-frr",
        kind="sonic",
        nos_version="202012",
        interfaces=[BoundInterface(name="Eth0", port_index=1, peer="leaf1", peer_port="Eth0")],
        host="spine-a.example.com",
    )


def _host_node():
    return BoundNode(
        name="host1",
        role=NodeRole.HOST,
        tier=3,
        profile="linux-host",
        kind="linux",
        nos_version="22.04",
        interfaces=[BoundInterface(name="enp1s0", port_index=1, peer="leaf1", peer_port="Eth8")],
        host="host0.example.com",
        vrf="vrf-fab1",
    )


class TestProbeNode:
    def test_switch_populates_l3_and_bgp(self):
        node = _switch_node()
        adapter = MagicMock()
        adapter.discover_all_interface_l3.return_value = {"Eth0": ("10.0.0.0", 31)}
        adapter.discover_bgp_identity.return_value = BgpIdentity(asn=65001, router_id="10.0.0.1")
        ex = MagicMock()
        result = probe_node(node, executor=ex, adapter=adapter, is_host=False)
        assert result.interfaces[0].ip == "10.0.0.0"
        assert result.interfaces[0].prefix_len == 31
        assert result.bgp_asn == 65001
        assert result.router_id == "10.0.0.1"
        # Bulk fetch issued exactly once (not per-interface).
        adapter.discover_all_interface_l3.assert_called_once_with(ex)

    def test_host_uses_default_ns_probe(self, monkeypatch):
        node = _host_node()
        ex = MagicMock()
        adapter = MagicMock()
        adapter.discover_bgp_identity.return_value = None  # plain host
        from fabricgym._infrastructure.fabric import adopt as adopt_mod

        monkeypatch.setattr(
            adopt_mod,
            "probe_host_all_interface_l3",
            lambda executor: {"enp1s0": ("32.0.1.1", 24)},
        )
        result = probe_node(node, executor=ex, adapter=adapter, is_host=True)
        assert result.interfaces[0].ip == "32.0.1.1"
        assert result.interfaces[0].prefix_len == 24
        assert result.bgp_asn is None
        assert result.router_id is None


class TestProbeAllFailFast:
    """The first probe failure must abort iteration and surface node
    identity so the operator can see which host rejected, and so we don't
    keep flooding the next nodes with auth attempts (would trip MaxAuthTries)."""

    def _bound(self) -> BoundTopology:
        return BoundTopology(
            name="t",
            template="flat",
            params={},
            platform="physical",
            credentials="creds",
            nodes=[_switch_node(), _host_node()],
            links=[],
        )

    def test_first_node_error_halts_and_attributes(self):
        bound = self._bound()
        ex_spine = MagicMock()
        ex_spine.host = "spine-a.example.com"
        ex_host = MagicMock()
        ex_host.host = "host0.example.com"

        adapter_spine = MagicMock()
        # Bulk address-table fetch is the first SSH call in probe_node;
        # auth failure there represents "first connection rejected."
        adapter_spine.discover_all_interface_l3.side_effect = RuntimeError(
            "Authentication failed for admin@spine-a"
        )
        adapter_host = MagicMock()
        # adapter_host must never be touched — spine1 should halt iteration.

        executors = {"spine1": ex_spine, "host1": ex_host}
        adapters = {"spine1": adapter_spine, "host1": adapter_host}

        with pytest.raises(AdoptProbeError) as excinfo:
            probe_all(bound, executors=executors, adapters=adapters)

        assert excinfo.value.node_name == "spine1"
        assert excinfo.value.host == "spine-a.example.com"
        # host1 was not probed.
        adapter_host.discover_all_interface_l3.assert_not_called()
        adapter_host.discover_bgp_identity.assert_not_called()
