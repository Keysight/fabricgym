"""Unit tests for cable_discovery.discover_for_inventory and its filtering rules."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest.mock import patch

import pytest

from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.inventory import InventoryDefaults, InventoryNode, PhysicalInventory
from fabricgym._infrastructure.fabric.cable_discovery import (
    discover_for_inventory,
    observed_chassis_ports,
    probe_all_lldp,
    resolve_to_links,
)
from fabricgym._infrastructure.fabric.nos_adapter import PeerInfo

FIXTURES = Path(__file__).parent.parent.parent.parent / "fixtures" / "lldp" / "clean-2x2"


def _captured_inventory() -> PhysicalInventory:
    """Inventory keyed to the sysnames in tests/fixtures/lldp/clean-2x2/.

    The fixture JSONs are real LLDP captures (with hostnames anonymized),
    so the keys here must match the sysnames inside those files. Synthetic
    tests that don't read from those fixtures should build their own inline
    inventory with generic role names instead.
    """
    return PhysicalInventory(
        name="captured-2x2",
        defaults=InventoryDefaults(kind="sonic", credentials="sonic-admin"),
        nodes={
            "spine-a": InventoryNode(role=NodeRole.SPINE, host="spine-a.test.local"),
            "spine-b": InventoryNode(role=NodeRole.SPINE, host="spine-b.test.local"),
            "leaf-a": InventoryNode(role=NodeRole.LEAF, host="leaf-a.test.local"),
            "leaf-b": InventoryNode(role=NodeRole.LEAF, host="leaf-b.test.local"),
        },
    )


def _synth_inventory() -> PhysicalInventory:
    """Generic 2-spine, 2-leaf inventory for tests that supply their own LLDP probe."""
    return PhysicalInventory(
        name="synth-2x2",
        defaults=InventoryDefaults(kind="sonic", credentials="sonic-admin"),
        nodes={
            "spine-a": InventoryNode(role=NodeRole.SPINE, host="spine-a.test.local"),
            "spine-b": InventoryNode(role=NodeRole.SPINE, host="spine-b.test.local"),
            "leaf-a": InventoryNode(role=NodeRole.LEAF, host="leaf-a.test.local"),
            "leaf-b": InventoryNode(role=NodeRole.LEAF, host="leaf-b.test.local"),
        },
    )


def _make_credentials_double():
    """A no-op CredentialStore-shaped object: cable_discovery only needs index access."""

    class _Stub:
        def __getitem__(self, key):
            return None

        def __contains__(self, key):
            return True

    return _Stub()


def _fake_probe_from_fixtures():
    """Patch _probe_node_lldp to read JSON from tests/fixtures/lldp/clean-2x2/<host>.json."""

    def _probe(host, credential, adapter):
        # `host` is the inventory node's host field (FQDN).
        # Strip the FQDN suffix to get the lookup key.
        first_label = host.split(".", 1)[0]
        path = FIXTURES / f"{first_label}.json"
        doc = json.loads(path.read_text())
        # Reuse the SONiC adapter's parser by constructing a fake executor.
        from unittest.mock import MagicMock

        executor = MagicMock()
        result = MagicMock()
        result.stdout = json.dumps(doc)
        executor.execute_single.return_value = result
        from fabricgym.sonic.driver import SONiCDriver

        return SONiCDriver().discover_peer_topology(executor)

    return _probe


@pytest.fixture(autouse=True)
def _no_port_aliases(monkeypatch):
    """Probes here fake LLDP only; the alias probe reports no aliases unless a test says so."""
    monkeypatch.setattr(
        "fabricgym._infrastructure.fabric.cable_discovery._probe_node_aliases",
        lambda host, credential, adapter: {},
    )


class TestDiscoverForInventory:
    def test_returns_symmetric_links_only(self):
        inventory = _captured_inventory()
        with patch(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp",
            new=_fake_probe_from_fixtures(),
        ):
            links = discover_for_inventory(inventory, _make_credentials_double())

        # 16 cables in clean-2x2 (4 per spine-leaf pair × 4 pairs)
        assert len(links) == 16
        # Each link references known inventory nodes
        for link in links:
            assert link.a[0] in inventory.nodes
            assert link.b[0] in inventory.nodes

    def test_drops_non_inventory_neighbors(self):
        """eth0 → mgmt switch and Ethernet0..12 → host0 are filtered (sysnames not in inventory)."""
        inventory = _captured_inventory()
        with patch(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp",
            new=_fake_probe_from_fixtures(),
        ):
            links = discover_for_inventory(inventory, _make_credentials_double())

        non_fabric_sysnames = {"mgmtsw01", "host0", "id"}
        for link in links:
            assert link.a[0] not in non_fabric_sysnames
            assert link.b[0] not in non_fabric_sysnames

    def test_link_canonical_ordering(self):
        """Each undirected cable appears exactly once; endpoints sorted by node-key lex."""
        inventory = _captured_inventory()
        with patch(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp",
            new=_fake_probe_from_fixtures(),
        ):
            links = discover_for_inventory(inventory, _make_credentials_double())

        # No duplicate (unordered) cables.
        seen: set[frozenset] = set()
        for link in links:
            key = frozenset({link.a, link.b})
            assert key not in seen, f"Duplicate cable: {link}"
            seen.add(key)

    def test_inventory_peer_with_mac_subtype_raises(self):
        """If a fabric peer (inventory node) advertises with subtype mac, surface it loudly."""
        inventory = _synth_inventory()

        def _mac_subtype_probe(host, credential, adapter):
            label = host.split(".", 1)[0]
            # spine-a reports leaf-b with subtype=mac. leaf-b reports back symmetrically.
            if label == "spine-a":
                return {
                    "Ethernet96": PeerInfo(
                        sysname="leaf-b",
                        port_id="aa:bb:cc:00:00:01",
                        port_id_subtype="mac",
                        port_description=None,
                    )
                }
            if label == "leaf-b":
                return {
                    "Ethernet96": PeerInfo(
                        sysname="spine-a",
                        port_id="aa:bb:cc:00:00:02",
                        port_id_subtype="mac",
                        port_description=None,
                    )
                }
            return {}

        with patch(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp",
            new=_mac_subtype_probe,
        ):
            with pytest.raises(ValueError) as excinfo:
                discover_for_inventory(inventory, _make_credentials_double())

        msg = str(excinfo.value)
        assert "leaf-b" in msg or "spine-a" in msg
        assert "mac" in msg
        assert "ifname" in msg or "local" in msg

    def test_probe_failure_raises_with_summary(self):
        """If any node probe raises, discover_for_inventory raises RuntimeError with a summary."""
        inventory = _synth_inventory()

        def _flaky_probe(host, credential, adapter):
            label = host.split(".", 1)[0]
            if label == "spine-a":
                raise ConnectionError("ssh timeout")
            return {}  # other nodes succeed but find nothing

        with patch(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp",
            new=_flaky_probe,
        ):
            with pytest.raises(RuntimeError) as excinfo:
                discover_for_inventory(inventory, _make_credentials_double())

        msg = str(excinfo.value)
        assert "spine-a" in msg
        assert "ssh timeout" in msg
        assert "1 of 4" in msg or "1 of" in msg  # tolerate count formatting

    def test_asymmetric_entry_warned_and_dropped(self, caplog):
        """If A reports B as peer but B doesn't report A, the entry is dropped
        with a warning; the symmetric cable beside it still resolves."""
        inventory = _synth_inventory()

        def _asymmetric_probe(host, credential, adapter):
            label = host.split(".", 1)[0]
            if label == "spine-a":
                return {
                    "Ethernet96": _peer("leaf-b", "Ethernet96"),  # leaf-b never reports back
                    "Ethernet0": _peer("leaf-a", "Ethernet0"),
                }
            if label == "leaf-a":
                return {"Ethernet0": _peer("spine-a", "Ethernet0")}
            return {}

        with patch(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp",
            new=_asymmetric_probe,
        ):
            with caplog.at_level(logging.WARNING):
                links = discover_for_inventory(inventory, _make_credentials_double())

        assert [(lk.a, lk.b) for lk in links] == [
            (("leaf-a", "Ethernet0"), ("spine-a", "Ethernet0"))
        ]
        assert any("asymmetric" in r.message.lower() for r in caplog.records)

    def test_every_entry_asymmetric_raises_instead_of_an_empty_plant(self, monkeypatch):
        """Neighbors matched inventory nodes but no cable was confirmed from
        both ends (e.g. peers reporting ports by an alias the far side does not
        know): fail rather than record `cables: []`."""

        def probe(host, credential, adapter):
            if host.startswith("spine-a"):
                return {"Ethernet0": _peer("leaf-a", "fortyGigE0/0")}
            if host.startswith("leaf-a"):
                return {"Ethernet0": _peer("spine-a", "fortyGigE0/0")}
            return {}

        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp", probe
        )

        with pytest.raises(ValueError) as info:
            discover_for_inventory(_synth_inventory(), _make_credentials_double())

        assert "spine-a:Ethernet0" in str(info.value)
        assert "fortyGigE0/0" in str(info.value)

    def test_aresone_chassis_peer_routes_to_owning_sibling(self, monkeypatch):
        """LLDP from a leaf reporting an AresONE chassis (one system-name, many
        port-IDs) routes each cable to the chassis sibling that owns that port."""
        inv = PhysicalInventory.model_validate(
            {
                "name": "test",
                "defaults": {"kind": "sonic", "credentials": "sonic-admin"},
                "nodes": {
                    "leaf-a": {"role": "leaf", "host": "leaf-a.test.local"},
                    "aresone-p1": {
                        "role": "host",
                        "kind": "ixos",
                        "credentials": "aresone-admin",
                        "chassis": "aresone1",
                        "host": "aresone1.test.local",
                        "ports": ["1.1.1"],
                    },
                    "aresone-p2": {
                        "role": "host",
                        "kind": "ixos",
                        "credentials": "aresone-admin",
                        "chassis": "aresone1",
                        "host": "aresone1.test.local",
                        "ports": ["1.1.2"],
                    },
                },
            }
        )

        def fake_probe(host, credential, adapter):
            if host == "leaf-a.test.local":
                return {
                    "Ethernet0": PeerInfo(
                        sysname="aresone1",
                        port_id="1.1.1",
                        port_id_subtype="ifname",
                        port_description=None,
                    ),
                    "Ethernet4": PeerInfo(
                        sysname="aresone1",
                        port_id="1.1.2",
                        port_id_subtype="ifname",
                        port_description=None,
                    ),
                }
            return {}  # ixos nodes never probed

        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp",
            fake_probe,
        )
        credentials = _make_credentials_double()
        links = discover_for_inventory(inv, credentials)

        # Two cables, each to the right sibling.
        pair_set = {frozenset({tuple(lk.a), tuple(lk.b)}) for lk in links}
        assert frozenset({("aresone-p1", "1.1.1"), ("leaf-a", "Ethernet0")}) in pair_set
        assert frozenset({("aresone-p2", "1.1.2"), ("leaf-a", "Ethernet4")}) in pair_set

    def test_ambiguous_host_label_match_raises(self, monkeypatch):
        """Two non-chassis nodes whose hosts share a first DNS label (e.g. bound
        to the same physical machine, or just coincidentally similar names in
        different domains) must fail loudly rather than silently resolving to
        whichever one comes first in dict-iteration order."""
        inv = PhysicalInventory.model_validate(
            {
                "name": "test",
                "defaults": {"kind": "sonic", "credentials": "sonic-admin"},
                "nodes": {
                    "spine-a": {"role": "spine", "host": "spine-a.example.com"},
                    "leaf-a": {"role": "leaf", "host": "leaf-a.example.com"},
                    "leaf-b": {"role": "leaf", "host": "leaf-a.other.example.com"},
                },
            }
        )

        def fake_probe(host, credential, adapter):
            if host == "spine-a.example.com":
                return {
                    "Ethernet0": PeerInfo(
                        sysname="leaf-a",
                        port_id="Ethernet0",
                        port_id_subtype="ifname",
                        port_description=None,
                    ),
                }
            return {}

        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp",
            fake_probe,
        )
        credentials = _make_credentials_double()

        with pytest.raises(ValueError) as excinfo:
            discover_for_inventory(inv, credentials)

        msg = str(excinfo.value)
        assert "leaf-a" in msg
        assert "leaf-b" in msg
        assert "leaf-a.example.com" in msg
        assert "leaf-a.other.example.com" in msg

    def test_unique_host_label_match_resolves(self, monkeypatch):
        """Sanity check for the non-ambiguous case: a sysname whose first DNS
        label uniquely matches one non-chassis node's host resolves cleanly."""
        inv = PhysicalInventory.model_validate(
            {
                "name": "test",
                "defaults": {"kind": "sonic", "credentials": "sonic-admin"},
                "nodes": {
                    "spine-a": {"role": "spine", "host": "spine-a.example.com"},
                    "leaf-a": {"role": "leaf", "host": "leaf-a.example.com"},
                },
            }
        )

        def fake_probe(host, credential, adapter):
            if host == "spine-a.example.com":
                return {
                    "Ethernet0": PeerInfo(
                        sysname="leaf-a",
                        port_id="Ethernet0",
                        port_id_subtype="ifname",
                        port_description=None,
                    ),
                }
            if host == "leaf-a.example.com":
                return {
                    "Ethernet0": PeerInfo(
                        sysname="spine-a",
                        port_id="Ethernet0",
                        port_id_subtype="ifname",
                        port_description=None,
                    ),
                }
            return {}

        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp",
            fake_probe,
        )
        credentials = _make_credentials_double()
        links = discover_for_inventory(inv, credentials)

        endpoints = {frozenset({lk.a, lk.b}) for lk in links}
        assert endpoints == {
            frozenset({("spine-a", "Ethernet0"), ("leaf-a", "Ethernet0")}),
        }

    def test_kind_ixos_nodes_not_probed(self, monkeypatch):
        """The walker must not attempt SSH against kind: ixos nodes."""
        inv = PhysicalInventory.model_validate(
            {
                "name": "test",
                "defaults": {"kind": "sonic", "credentials": "sonic-admin"},
                "nodes": {
                    "leaf-a": {"role": "leaf", "host": "leaf-a.test.local"},
                    "aresone-p1": {
                        "role": "host",
                        "kind": "ixos",
                        "credentials": "aresone-admin",
                        "chassis": "aresone1",
                        "host": "aresone1.test.local",
                        "ports": ["1.1.1"],
                    },
                },
            }
        )
        probed_hosts: list[str] = []

        def fake_probe(host, credential, adapter):
            probed_hosts.append(host)
            return {}

        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp",
            fake_probe,
        )
        credentials = _make_credentials_double()
        discover_for_inventory(inv, credentials)
        assert "aresone1.test.local" not in probed_hosts
        assert "leaf-a.test.local" in probed_hosts

    def test_probe_dials_control_address_when_set(self, monkeypatch):
        """A node with a control_address override must be dialed there, not at `host`."""
        inv = PhysicalInventory.model_validate(
            {
                "name": "test",
                "defaults": {"kind": "sonic", "credentials": "sonic-admin"},
                "nodes": {
                    "leaf-a": {
                        "role": "leaf",
                        "host": "leaf-a.example.com",
                        "control_address": "192.0.2.10",
                    },
                },
            }
        )
        probed_hosts: list[str] = []

        def fake_probe(host, credential, adapter):
            probed_hosts.append(host)
            return {}

        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp",
            fake_probe,
        )
        credentials = _make_credentials_double()
        discover_for_inventory(inv, credentials)
        assert probed_hosts == ["192.0.2.10"]
        assert "leaf-a.example.com" not in probed_hosts


class TestProbeResolveSplit:
    """The probe/resolve split lets the discover CLI insert node_groups
    expansion between LLDP collection and cable-plant resolution."""

    def test_observed_chassis_ports_aggregates_by_sysname(self):
        raw = {
            "leaf-a": {
                "Ethernet64": PeerInfo(
                    sysname="ARES1",
                    port_id="1.1",
                    port_id_subtype="ifname",
                    port_description=None,
                ),
                "Ethernet65": PeerInfo(
                    sysname="ares1",
                    port_id="1.2",
                    port_id_subtype="ifname",
                    port_description=None,
                ),
            },
        }
        # Lowercased keys, deduped port sets.
        assert observed_chassis_ports(raw) == {"ares1": {"1.1", "1.2"}}

    def test_resolver_uses_sysname_when_host_is_ip(self, monkeypatch):
        """Expanded nodes whose `host` is an IP need explicit `sysname` for
        the cable resolver to match leaf-side LLDP peers."""
        inv = PhysicalInventory.model_validate(
            {
                "file_kind": "physical_inventory",
                "name": "g",
                "defaults": {"kind": "sonic", "credentials": "sonic-admin"},
                "nodes": {
                    "leaf-a": {"role": "leaf", "host": "leaf-a.test.local"},
                },
                "node_groups": {
                    "chx": {
                        "role": "host",
                        "kind": "ixos",
                        "credentials": "ares-admin",
                        "host": "192.0.2.10",
                        "sysname": "chassis-x",
                        "port_count": 1,
                    }
                },
            }
        )

        def fake_probe(host, credential, adapter):
            if host == "leaf-a.test.local":
                return {
                    "Ethernet0": PeerInfo(
                        sysname="chassis-x",
                        port_id="1.1",
                        port_id_subtype="ifname",
                        port_description=None,
                    ),
                }
            return {}

        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp",
            fake_probe,
        )
        raw = probe_all_lldp(inv, _make_credentials_double())
        expanded, _ = inv.expand_node_groups(observed_chassis_ports(raw))
        links = resolve_to_links(expanded, raw)
        endpoints = {frozenset({lk.a, lk.b}) for lk in links}
        assert endpoints == {
            frozenset({("chx-1-1", "1.1"), ("leaf-a", "Ethernet0")}),
        }

    def test_probe_then_expand_then_resolve_yields_chassis_links(self, monkeypatch):
        """End-to-end of the new flow: probe → group expansion → resolve."""
        inv = PhysicalInventory.model_validate(
            {
                "file_kind": "physical_inventory",
                "name": "g",
                "defaults": {"kind": "sonic", "credentials": "sonic-admin"},
                "nodes": {
                    "leaf-a": {"role": "leaf", "host": "leaf-a.test.local"},
                },
                "node_groups": {
                    "aresone": {
                        "role": "host",
                        "kind": "ixos",
                        "credentials": "ares-admin",
                        "chassis": "aresone1",
                        "host": "ares1.test.local",
                        "port_count": 2,
                    }
                },
            }
        )

        def fake_probe(host, credential, adapter):
            if host == "leaf-a.test.local":
                return {
                    "Ethernet64": PeerInfo(
                        sysname="ares1",
                        port_id="1.1",
                        port_id_subtype="ifname",
                        port_description=None,
                    ),
                    "Ethernet65": PeerInfo(
                        sysname="ares1",
                        port_id="1.2",
                        port_id_subtype="ifname",
                        port_description=None,
                    ),
                }
            return {}

        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp",
            fake_probe,
        )

        raw = probe_all_lldp(inv, _make_credentials_double())
        expanded, _ = inv.expand_node_groups(observed_chassis_ports(raw))
        links = resolve_to_links(expanded, raw)

        assert set(expanded.nodes) == {"leaf-a", "aresone-1-1", "aresone-1-2"}
        endpoints = {frozenset({lk.a, lk.b}) for lk in links}
        assert endpoints == {
            frozenset({("aresone-1-1", "1.1"), ("leaf-a", "Ethernet64")}),
            frozenset({("aresone-1-2", "1.2"), ("leaf-a", "Ethernet65")}),
        }


def _peer(sysname: str, port_id: str) -> PeerInfo:
    return PeerInfo(
        sysname=sysname, port_id=port_id, port_id_subtype="local", port_description=None
    )


def _ip_only_inventory() -> PhysicalInventory:
    """Switches bound by bare IP: no name to match an LLDP sysname against."""
    return PhysicalInventory(
        name="ip-only",
        defaults=InventoryDefaults(kind="sonic", credentials="sonic-admin"),
        nodes={
            "spine1": InventoryNode(role=NodeRole.SPINE, host="192.0.2.6"),
            "leaf1": InventoryNode(role=NodeRole.LEAF, host="192.0.2.8"),
        },
    )


class TestUnmatchedNeighbors:
    """LLDP neighbors that resolve to no inventory node are filtered (a mgmt
    switch, hosts), but never silently: a discover that saw neighbors and
    matched none of them must fail rather than record an empty cable plant."""

    def test_neighbors_seen_but_none_matched_raises_naming_them(self, monkeypatch):
        # Every switch reports the factory hostname, so no peer resolves.
        def probe(host, credential, adapter):
            return {
                "Ethernet0": _peer("sonic", "Ethernet0"),
                "Ethernet4": _peer("sonic", "Ethernet4"),
            }

        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp", probe
        )

        with pytest.raises(ValueError) as info:
            discover_for_inventory(_synth_inventory(), _make_credentials_double())

        message = str(info.value)
        assert "'sonic'" in message
        assert "spine-a:Ethernet0" in message
        assert "{name, ip}" not in message  # hosts here are names, not IPs

    def test_ip_only_hosts_get_the_name_binding_hint(self, monkeypatch):
        def probe(host, credential, adapter):
            peer = "leaf1" if host == "192.0.2.6" else "spine1"
            return {"Ethernet0": _peer(peer, "Ethernet0")}

        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp", probe
        )

        with pytest.raises(ValueError) as info:
            discover_for_inventory(_ip_only_inventory(), _make_credentials_double())

        assert "{name, ip}" in str(info.value)

    def test_some_unmatched_neighbors_get_one_grouped_warning(self, caplog):
        """The clean-2x2 capture also sees a mgmt switch and a host: cables
        still resolve, and the ignored neighbors are named in one warning."""
        with patch(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp",
            new=_fake_probe_from_fixtures(),
        ):
            with caplog.at_level(logging.WARNING):
                links = discover_for_inventory(_captured_inventory(), _make_credentials_double())

        assert len(links) == 16
        unmatched = [r for r in caplog.records if "not in the inventory" in r.getMessage()]
        assert len(unmatched) == 1
        assert "mgmtsw01" in unmatched[0].getMessage()
        assert "host0" in unmatched[0].getMessage()

    def test_no_neighbors_at_all_is_an_empty_plant_not_an_error(self, monkeypatch):
        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp",
            lambda host, credential, adapter: {},
        )
        assert discover_for_inventory(_synth_inventory(), _make_credentials_double()) == []


class TestPortAliases:
    def test_peer_ports_reported_by_alias_resolve_to_interface_names(self, monkeypatch):
        """SONiC advertises a port's alias (`fortyGigE0/0` on the S6000 layout)
        as its LLDP port id. Each peer's own PORT-table alias map turns it back
        into the interface name, so both ends of the cable agree."""
        aliases = {f"Ethernet{4 * i}": f"fortyGigE0/{4 * i}" for i in range(4)}
        by_alias = {alias: name for name, alias in aliases.items()}

        def probe(host, credential, adapter):
            if host.startswith("spine-a"):
                return {"Ethernet0": _peer("leaf-a", "fortyGigE0/4")}
            if host.startswith("leaf-a"):
                return {"Ethernet4": _peer("spine-a", "fortyGigE0/0")}
            return {}

        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_lldp", probe
        )
        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.cable_discovery._probe_node_aliases",
            lambda host, credential, adapter: by_alias,
        )

        links = discover_for_inventory(_synth_inventory(), _make_credentials_double())

        assert [(lk.a, lk.b) for lk in links] == [
            (("leaf-a", "Ethernet4"), ("spine-a", "Ethernet0"))
        ]
