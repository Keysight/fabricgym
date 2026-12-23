"""Unit tests for PhysicalInventory, InventoryNode, InventoryLink."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.inventory import (
    InventoryLink,
    InventoryNode,
    InventoryNodeGroup,
    PhysicalInventory,
    natural_sort_key,
)


class TestInventoryNode:
    def test_minimal(self):
        node = InventoryNode(role=NodeRole.SPINE, host="spine-a.test.local")
        assert node.role == NodeRole.SPINE
        assert node.host == "spine-a.test.local"
        assert node.kind is None
        assert node.credentials is None

    def test_vrf_per_interface_defaults_to_none(self):
        node = InventoryNode(role=NodeRole.HOST, host="host0.example")
        assert node.vrf_per_interface is None

    def test_vrf_per_interface_carries_dict(self):
        node = InventoryNode(
            role=NodeRole.HOST,
            host="orch.example",
            vrf_per_interface={"enp1s0": "vrf-fab1", "enp2s0": "vrf-fab2"},
        )
        assert node.vrf_per_interface == {"enp1s0": "vrf-fab1", "enp2s0": "vrf-fab2"}

    def test_gnmi_field_defaults_to_none(self):
        node = InventoryNode(role=NodeRole.LEAF, host="leaf-a.test.local")
        assert node.gnmi is None

    def test_gnmi_field_round_trips_through_dict(self):
        """Operator-authored gnmi: block on a leaf survives validate/dump."""
        from fabricgym._domain.fabric.gnmi import GnmiConfig, GnmiTlsMode

        raw = {
            "role": "leaf",
            "host": "leaf-a.test.local",
            "gnmi": {
                "port": 50051,
                "tls_mode": "mtls-skip-verify",
                "credential_ref": "sonic-mtls-client",
            },
        }
        node = InventoryNode.model_validate(raw)
        assert node.gnmi == GnmiConfig(
            port=50051,
            tls_mode=GnmiTlsMode.MTLS_SKIP_VERIFY,
            credential_ref="sonic-mtls-client",
        )
        assert node.model_dump(mode="json")["gnmi"] == raw["gnmi"]


class TestPhysicalInventory:
    def _minimal_yaml(self) -> dict:
        return {
            "file_kind": "physical_inventory",
            "name": "clos-2x2",
            "defaults": {"kind": "sonic", "credentials": "sonic-admin"},
            "nodes": {
                "spine-a": {"role": "spine", "host": "spine-a.test.local"},
                "spine-b": {"role": "spine", "host": "spine-b.test.local"},
                "leaf-a": {"role": "leaf", "host": "leaf-a.test.local"},
                "leaf-b": {"role": "leaf", "host": "leaf-b.test.local"},
            },
        }

    def test_load_minimal(self):
        inv = PhysicalInventory.model_validate(self._minimal_yaml())
        assert inv.name == "clos-2x2"
        assert set(inv.nodes) == {"spine-a", "spine-b", "leaf-a", "leaf-b"}
        assert inv.links == []

    def test_kind_cascade_per_node_overrides_defaults(self):
        data = self._minimal_yaml()
        data["nodes"]["spine-a"]["kind"] = "nxos"
        inv = PhysicalInventory.model_validate(data)
        assert inv.kind_for("spine-a") == "nxos"
        assert inv.kind_for("spine-b") == "sonic"

    def test_credentials_cascade_per_node_overrides_defaults(self):
        data = self._minimal_yaml()
        data["nodes"]["leaf-a"]["credentials"] = "lab2-admin"
        inv = PhysicalInventory.model_validate(data)
        assert inv.credentials_for("leaf-a") == "lab2-admin"
        assert inv.credentials_for("leaf-b") == "sonic-admin"

    def test_kind_missing_raises_with_helpful_message(self):
        data = self._minimal_yaml()
        del data["defaults"]["kind"]
        inv = PhysicalInventory.model_validate(data)
        with pytest.raises(ValueError) as excinfo:
            inv.kind_for("spine-a")
        assert "spine-a" in str(excinfo.value)
        assert "kind" in str(excinfo.value)
        assert "defaults.kind" in str(excinfo.value)

    def test_credentials_missing_raises(self):
        data = self._minimal_yaml()
        del data["defaults"]["credentials"]
        inv = PhysicalInventory.model_validate(data)
        with pytest.raises(ValueError) as excinfo:
            inv.credentials_for("spine-a")
        assert "spine-a" in str(excinfo.value)
        assert "credentials" in str(excinfo.value)
        assert "defaults.credentials" in str(excinfo.value)

    def test_nodes_by_role_returns_sorted_keys_for_role(self):
        inv = PhysicalInventory.model_validate(self._minimal_yaml())
        assert inv.nodes_by_role(NodeRole.SPINE) == ["spine-a", "spine-b"]
        assert inv.nodes_by_role(NodeRole.LEAF) == ["leaf-a", "leaf-b"]
        assert inv.nodes_by_role(NodeRole.HOST) == []

    def test_kind_for_unknown_key_raises(self):
        inv = PhysicalInventory.model_validate(self._minimal_yaml())
        with pytest.raises(ValueError) as excinfo:
            inv.kind_for("nonexistent")
        assert "nonexistent" in str(excinfo.value)
        assert "clos-2x2" in str(excinfo.value)

    def test_credentials_for_unknown_key_raises(self):
        inv = PhysicalInventory.model_validate(self._minimal_yaml())
        with pytest.raises(ValueError) as excinfo:
            inv.credentials_for("nonexistent")
        assert "nonexistent" in str(excinfo.value)
        assert "clos-2x2" in str(excinfo.value)

    def test_invalid_inventory_key_rejected(self):
        data = self._minimal_yaml()
        data["nodes"]["SPINE-A"] = data["nodes"].pop("spine-a")  # uppercase fails regex
        with pytest.raises(ValidationError) as excinfo:
            PhysicalInventory.model_validate(data)
        assert "SPINE-A" in str(excinfo.value) or "regex" in str(excinfo.value).lower()

    def test_link_endpoint_must_reference_known_node(self):
        data = self._minimal_yaml()
        data["links"] = [{"a": ["spine-a", "Ethernet96"], "b": ["leaf-z", "Ethernet96"]}]
        with pytest.raises(ValidationError) as excinfo:
            PhysicalInventory.model_validate(data)
        assert "leaf-z" in str(excinfo.value)

    def test_links_load(self):
        data = self._minimal_yaml()
        data["links"] = [
            {"a": ["spine-a", "Ethernet96"], "b": ["leaf-a", "Ethernet96"]},
            {"a": ["spine-a", "Ethernet100"], "b": ["leaf-a", "Ethernet100"]},
        ]
        inv = PhysicalInventory.model_validate(data)
        assert len(inv.links) == 2
        assert inv.links[0].a == ("spine-a", "Ethernet96")
        assert inv.links[1].b == ("leaf-a", "Ethernet100")

    def test_invalid_role_rejected(self):
        data = self._minimal_yaml()
        data["nodes"]["spine-a"]["role"] = "spline"
        with pytest.raises(ValidationError):
            PhysicalInventory.model_validate(data)

    def test_duplicate_host_rejected(self):
        data = self._minimal_yaml()
        data["nodes"]["spine-b"]["host"] = data["nodes"]["spine-a"]["host"]
        with pytest.raises(ValidationError) as excinfo:
            PhysicalInventory.model_validate(data)
        assert "host" in str(excinfo.value).lower()

    def test_vrf_per_interface_round_trips(self):
        data = self._minimal_yaml()
        data["nodes"]["host0"] = {
            "role": "host",
            "host": "host0.example",
            "kind": "linux",
            "credentials": "host-admin",
            "vrf_per_interface": {
                "enp29s0f0np0": "vrf-fab7",
                "enp29s0f1np1": "vrf-fab8",
            },
        }
        inv = PhysicalInventory.model_validate(data)
        assert inv.nodes["host0"].vrf_per_interface == {
            "enp29s0f0np0": "vrf-fab7",
            "enp29s0f1np1": "vrf-fab8",
        }


class TestInventoryLink:
    def test_endpoint_tuple_serializes(self):
        link = InventoryLink(a=("spine-a", "Ethernet96"), b=("leaf-a", "Ethernet96"))
        dumped = link.model_dump(mode="json")
        assert dumped["a"] == ["spine-a", "Ethernet96"]
        assert dumped["b"] == ["leaf-a", "Ethernet96"]


class TestInventoryYamlRoundTrip:
    def test_inline_flow_style_survives_round_trip(self, tmp_path):
        # The real-world use case for `inventory discover --apply`:
        # load a hand-curated file, then save back to the same path.
        # Inline { … } style on nodes and link maps should be preserved.
        src = tmp_path / "lab.yaml"
        src.write_text(
            """\
file_kind: physical_inventory
name: testlab
defaults:
  kind: sonic
  credentials: sonic-admin
nodes:
  spine-a:   { role: spine, host: spine-a.test.local }
  spine-b: { role: spine, host: spine-b.test.local }
  leaf-a: { role: leaf,  host: leaf-a.test.local }
  leaf-b:   { role: leaf,  host: leaf-b.test.local }
links:
  - { a: [spine-a, Ethernet96], b: [leaf-a, Ethernet96] }
"""
        )
        inv = PhysicalInventory.load_yaml(src)
        # Save back to the same path — this is how `inventory discover --apply` works.
        inv.save_yaml(src)
        text = src.read_text()
        # Inline { … } form should survive for nodes and links.
        assert "{ role: spine" in text or "{role: spine" in text
        assert "{ a: [spine-a" in text or "{a: [spine-a" in text

    def test_node_groups_block_survives_round_trip(self, tmp_path):
        """node_groups: section is preserved when discover writes back."""
        src = tmp_path / "lab.yaml"
        src.write_text(
            """\
file_kind: physical_inventory
name: g
defaults:
  kind: sonic
  credentials: sonic-admin
nodes:
  leaf-a: { role: leaf, host: leaf-a.test.local }
node_groups:
  aresone:
    role: host
    kind: ixos
    credentials: ares-admin
    chassis: aresone1
    host: ares1.test.local
    port_count: 4
"""
        )
        inv = PhysicalInventory.load_yaml(src)
        inv.save_yaml(src)
        text = src.read_text()
        assert "node_groups:" in text
        assert "aresone:" in text
        assert "port_count: 4" in text

    def test_load_save_idempotent_on_block_style(self, tmp_path):
        """Block-style YAML round-trips to an equivalent model (no data churn)."""
        src = tmp_path / "lab.yaml"
        src.write_text(
            """\
file_kind: physical_inventory
name: testlab
defaults:
  kind: sonic
  credentials: sonic-admin
nodes:
  spine-a:
    role: spine
    host: spine-a.test.local
links: []
"""
        )
        inv = PhysicalInventory.load_yaml(src)
        # Save back to the same path.
        inv.save_yaml(src)
        # Equality is the strong assertion; relax to "both parse to same model"
        # if ruamel introduces whitespace drift.
        reloaded = PhysicalInventory.load_yaml(src)
        assert inv.model_dump(mode="json") == reloaded.model_dump(mode="json")

    def test_save_preserves_block_defaults_and_omits_unset_fields(self, tmp_path):
        # Round-trip must leave block-style `defaults:` block-style (not flatten
        # to flow), must NOT inject explicit `kind: null` / `credentials: null`
        # on nodes that originally omitted them, and must preserve comments
        # attached to existing keys.
        src = tmp_path / "lab.yaml"
        src.write_text(
            """\
file_kind: physical_inventory
name: testlab
defaults:
  kind: sonic
  credentials: sonic-admin
nodes:
  # spine row
  spine-a: { role: spine, host: spine-a.test.local }
  spine-b: { role: spine, host: spine-b.test.local }
links: []
"""
        )
        inv = PhysicalInventory.load_yaml(src)
        inv.save_yaml(src)
        text = src.read_text()

        assert "defaults:\n  kind: sonic\n  credentials: sonic-admin" in text
        assert "kind: null" not in text
        assert "credentials: null" not in text
        assert "# spine row" in text


class TestMatchResultLivesInDomain:
    def test_match_result_importable_from_domain(self):
        from fabricgym._domain.fabric.match_result import AssignedNode, MatchResult

        assigned = AssignedNode(
            role=NodeRole.SPINE, host="r.example", kind="sonic", credentials="sonic-admin"
        )
        result = MatchResult(
            node_assignments={"spine1": assigned},
            interface_names={("spine1", 1): "Ethernet96"},
        )
        assert result.node_assignments["spine1"].host == "r.example"
        assert result.interface_names[("spine1", 1)] == "Ethernet96"


class TestChassisGroup:
    def _base_data(self) -> dict:
        return {
            "name": "test",
            "defaults": {"kind": "ixos", "credentials": "aresone-admin"},
            "nodes": {
                "aresone-p1": {
                    "role": "host",
                    "host": "chassis.example.com",
                    "chassis": "aresone1",
                    "ports": ["1.1.1"],
                },
                "aresone-p2": {
                    "role": "host",
                    "host": "chassis.example.com",
                    "chassis": "aresone1",
                    "ports": ["1.1.2"],
                },
            },
        }

    def test_siblings_share_host_ok(self):
        inv = PhysicalInventory.model_validate(self._base_data())
        assert len(inv.nodes) == 2

    def test_siblings_must_agree_on_host(self):
        data = self._base_data()
        data["nodes"]["aresone-p2"]["host"] = "different.example.com"
        with pytest.raises(ValidationError, match=r"(?i)chassis.*aresone1.*host"):
            PhysicalInventory.model_validate(data)

    def test_siblings_must_agree_on_resolved_kind(self):
        data = self._base_data()
        data["nodes"]["aresone-p2"]["kind"] = "sonic"
        with pytest.raises(ValidationError, match=r"(?i)chassis.*aresone1.*kind"):
            PhysicalInventory.model_validate(data)

    def test_ports_sets_must_be_disjoint(self):
        data = self._base_data()
        data["nodes"]["aresone-p2"]["ports"] = ["1.1.1"]  # collision with p1
        with pytest.raises(ValidationError) as exc:
            PhysicalInventory.model_validate(data)
        msg = str(exc.value)
        assert "port '1.1.1'" in msg
        assert "aresone-p1" in msg
        assert "aresone-p2" in msg

    def test_cable_endpoint_must_be_owned_by_exactly_one_sibling(self):
        data = self._base_data()
        data["nodes"]["leaf-a"] = {"role": "leaf", "host": "leaf-a.example", "kind": "sonic"}
        data["links"] = [{"a": ["aresone-p1", "1.9.9"], "b": ["leaf-a", "Ethernet0"]}]
        with pytest.raises(ValidationError) as exc:
            PhysicalInventory.model_validate(data)
        msg = str(exc.value)
        assert "1.9.9" in msg
        assert "aresone-p1" in msg

    def test_non_chassis_nodes_may_not_share_host(self):
        """Two nodes WITHOUT a chassis tag still can't share host (existing rule)."""
        data = {
            "name": "test",
            "defaults": {"kind": "sonic", "credentials": "x"},
            "nodes": {
                "a": {"role": "leaf", "host": "same.example"},
                "b": {"role": "leaf", "host": "same.example"},
            },
        }
        with pytest.raises(ValidationError, match="sharing host"):
            PhysicalInventory.model_validate(data)


class TestL1SpeedMode:
    def test_l1_speed_mode_optional(self):
        node = InventoryNode(role=NodeRole.HOST, host="x.example")
        assert node.l1_speed_mode is None

    def test_l1_speed_mode_carries_value(self):
        node = InventoryNode(
            role=NodeRole.HOST,
            host="x.example",
            l1_speed_mode="100g_pam4_rs_fec",
        )
        assert node.l1_speed_mode == "100g_pam4_rs_fec"


class TestNodeGroups:
    def _group_yaml(self, port_count: int = 4) -> dict:
        return {
            "file_kind": "physical_inventory",
            "name": "g",
            "defaults": {"credentials": "sonic-admin", "kind": "sonic"},
            "nodes": {
                "leaf-a": {"role": "leaf", "host": "leaf-a.example"},
            },
            "node_groups": {
                "aresone": {
                    "role": "host",
                    "kind": "ixos",
                    "credentials": "ares-admin",
                    "host": "ares1.example",
                    "port_count": port_count,
                }
            },
        }

    def test_group_only_inventory_loads(self):
        data = {
            "file_kind": "physical_inventory",
            "name": "g",
            "node_groups": {
                "aresone": {
                    "role": "host",
                    "kind": "ixos",
                    "credentials": "ares-admin",
                    "host": "ares1.example",
                    "port_count": 2,
                }
            },
        }
        inv = PhysicalInventory.model_validate(data)
        assert inv.nodes == {}
        assert "aresone" in inv.node_groups

    def test_chassis_defaults_to_group_key_on_expansion(self):
        """Omitted `chassis:` on a group → expanded nodes inherit the group key."""
        inv = PhysicalInventory.model_validate(self._group_yaml(port_count=1))
        new_inv, _ = inv.expand_node_groups({"ares1": {"1.1"}})
        assert new_inv.nodes["aresone-1-1"].chassis == "aresone"

    def test_explicit_chassis_overrides_group_key(self):
        data = self._group_yaml(port_count=1)
        data["node_groups"]["aresone"]["chassis"] = "shared-tag"
        inv = PhysicalInventory.model_validate(data)
        new_inv, _ = inv.expand_node_groups({"ares1": {"1.1"}})
        assert new_inv.nodes["aresone-1-1"].chassis == "shared-tag"

    def test_empty_inventory_rejected(self):
        with pytest.raises(ValidationError, match="empty"):
            PhysicalInventory.model_validate({"file_kind": "physical_inventory", "name": "g"})

    def test_port_count_must_be_positive(self):
        with pytest.raises(ValidationError):
            InventoryNodeGroup(
                role=NodeRole.HOST,
                host="x.example",
                port_count=0,
            )

    def test_group_chassis_disagrees_with_explicit_node_rejected(self):
        data = self._group_yaml()
        data["nodes"]["aresone-extra"] = {
            "role": "host",
            "kind": "ixos",
            "credentials": "ares-admin",
            "chassis": "aresone",  # matches group key (default chassis tag)
            "host": "DIFFERENT.example",  # disagrees with group host
            "ports": ["9.9"],
        }
        with pytest.raises(ValidationError, match="disagree on host"):
            PhysicalInventory.model_validate(data)

    def test_expand_matches_port_count(self):
        inv = PhysicalInventory.model_validate(self._group_yaml(port_count=4))
        new_inv, msgs = inv.expand_node_groups({"ares1": {"1.1", "1.2", "1.3", "1.4"}})
        assert set(new_inv.nodes) == {
            "leaf-a",
            "aresone-1-1",
            "aresone-1-2",
            "aresone-1-3",
            "aresone-1-4",
        }
        port_lists = [new_inv.nodes[k].ports for k in sorted(new_inv.nodes) if k != "leaf-a"]
        assert port_lists == [["1.1"], ["1.2"], ["1.3"], ["1.4"]]
        assert any("expanded 4 node(s)" in m for m in msgs)

    def test_expand_count_too_high_raises(self):
        # Asking for more ports than are cabled is unrecoverable.
        inv = PhysicalInventory.model_validate(self._group_yaml(port_count=4))
        with pytest.raises(ValueError, match="port_count=4.*only 3 cabled"):
            inv.expand_node_groups({"ares1": {"1.1", "1.2", "1.3"}})

    def test_expand_count_below_observed_uses_subset(self):
        # Allowing port_count < observed lets the operator run a
        # reduced-scale experiment on the same chassis cabling.
        inv = PhysicalInventory.model_validate(self._group_yaml(port_count=2))
        new_inv, msgs = inv.expand_node_groups({"ares1": {"1.1", "1.2", "1.3", "1.4"}})
        # Deterministic subset = sorted-ascending first N.
        port_lists = [new_inv.nodes[k].ports for k in sorted(new_inv.nodes) if k != "leaf-a"]
        assert port_lists == [["1.1"], ["1.2"]]
        assert any("using 2 of 4" in m for m in msgs), msgs

    def test_expand_chassis_port_sort_is_natural_not_lexicographic(self):
        # AresONE chassis port_ids are "<card>.<port>" — both numeric. With
        # lexicographic sort, "1.10" comes before "1.2". Pick the natural
        # numeric order so port_count=2 means "1.1, 1.2" not "1.1, 1.10".
        inv = PhysicalInventory.model_validate(self._group_yaml(port_count=2))
        new_inv, _ = inv.expand_node_groups({"ares1": {"1.1", "1.2", "1.10", "1.11"}})
        port_lists = [new_inv.nodes[k].ports for k in sorted(new_inv.nodes) if k != "leaf-a"]
        # Lexicographic would pick {"1.1", "1.10"}; natural picks {"1.1", "1.2"}.
        assert port_lists == [["1.1"], ["1.2"]]

    def test_expand_chassis_unseen_raises(self):
        inv = PhysicalInventory.model_validate(self._group_yaml(port_count=2))
        with pytest.raises(ValueError, match="LLDP saw no peers"):
            inv.expand_node_groups({"unrelated": {"1.1"}})

    def test_expand_with_ip_host_hints_at_sysname_field(self):
        data = self._group_yaml(port_count=1)
        data["node_groups"]["aresone"]["host"] = "192.0.2.10"
        inv = PhysicalInventory.model_validate(data)
        with pytest.raises(ValueError, match="Set 'sysname:'"):
            inv.expand_node_groups({"ares1": {"1.1"}})

    def test_expand_uses_sysname_as_expanded_host(self):
        """When the group sets `sysname`, expanded nodes get it as their `host`
        (so the resolver's first-DNS-label trick keeps working and SSH targets
        a name `/etc/hosts` or DNS resolves back to the IP)."""
        data = self._group_yaml(port_count=2)
        data["node_groups"]["aresone"]["host"] = "192.0.2.10"
        data["node_groups"]["aresone"]["sysname"] = "chassis-x"
        inv = PhysicalInventory.model_validate(data)
        new_inv, _ = inv.expand_node_groups({"chassis-x": {"1.1", "1.2"}})
        assert "aresone-1-1" in new_inv.nodes
        assert new_inv.nodes["aresone-1-1"].host == "chassis-x"

    def test_expand_idempotent_when_already_expanded(self):
        inv = PhysicalInventory.model_validate(self._group_yaml(port_count=2))
        # First expansion materializes the nodes.
        once, _ = inv.expand_node_groups({"ares1": {"1.1", "1.2"}})
        # Re-run: existing aresone-* nodes are detected, no new ones added,
        # and an observation set that wouldn't match port_count is ignored
        # (because we skip the group entirely when it's already expanded).
        twice, msgs = once.expand_node_groups({"ares1": {"1.1", "1.2", "1.3"}})
        assert set(twice.nodes) == set(once.nodes)
        assert any("leaving in place" in m for m in msgs)

    def test_expanded_node_inherits_group_attrs(self):
        inv = PhysicalInventory.model_validate(self._group_yaml(port_count=1))
        new_inv, _ = inv.expand_node_groups({"ares1": {"1.1"}})
        node = new_inv.nodes["aresone-1-1"]
        assert node.role == NodeRole.HOST
        assert node.host == "ares1.example"
        assert node.kind == "ixos"
        assert node.credentials == "ares-admin"
        assert node.chassis == "aresone"  # defaulted from group key
        assert node.ports == ["1.1"]


def test_natural_sort_key_orders_digit_runs_and_tolerates_mixed_tokens():
    """Digit runs compare as numbers wherever they sit, and a token that is
    text in one name and digits in another compares without a TypeError."""
    assert sorted(["leaf10", "leaf2", "leaf1"], key=natural_sort_key) == [
        "leaf1",
        "leaf2",
        "leaf10",
    ]
    assert sorted(["1.10", "1.a", "1.2"], key=natural_sort_key) == ["1.2", "1.10", "1.a"]
    assert sorted(["spine1", "spine"], key=natural_sort_key) == ["spine", "spine1"]
