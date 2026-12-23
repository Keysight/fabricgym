import pytest

from fabricgym._application.topology_builder import TopologyBuilder
from fabricgym._domain.fabric.binding import RoleBinding
from fabricgym._domain.fabric.errors import BindingError
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.profile import DeviceProfile, InterfaceNaming
from fabricgym._domain.fabric.templates.clos import ClosTemplate


def _make_profiles() -> dict[str, DeviceProfile]:
    return {
        "sonic-spine": DeviceProfile(
            name="sonic-spine",
            kind="sonic",
            nos_version="202305",
            nos_interface_naming=InterfaceNaming(format="eth{n}"),
            defaults={"mtu": 9000},
            fabric_link_config=["ip addr add {ip}/{prefix_len} dev {interface}"],
            global_config=["sysctl -w net.ipv4.ip_forward=1"],
        ),
        "sonic-leaf": DeviceProfile(
            name="sonic-leaf",
            kind="sonic",
            nos_version="202305",
            nos_interface_naming=InterfaceNaming(format="eth{n}"),
            defaults={"mtu": 9000},
            fabric_link_config=["ip addr add {ip}/{prefix_len} dev {interface}"],
            host_link_config=["ip addr add {ip}/{prefix_len} dev {interface}"],
            global_config=["sysctl -w net.ipv4.ip_forward=1"],
        ),
        "linux-netshoot": DeviceProfile(
            name="linux-netshoot",
            kind="linux",
            nos_version="latest",
            nos_interface_naming=InterfaceNaming(format="eth{n}"),
            defaults={"mtu": 1500},
            host_link_config=["ip addr add {ip}/{prefix_len} dev {interface}"],
        ),
    }


def _make_binding() -> RoleBinding:
    return RoleBinding(
        defaults={
            NodeRole.SPINE: "sonic-spine",
            NodeRole.LEAF: "sonic-leaf",
            NodeRole.HOST: "linux-netshoot",
        }
    )


class TestTopologyBuilderTemplateParams:
    def test_binding_template_params_flow_to_template(self):
        """Structured template params (e.g. nested uplinks dict) on a binding must flow through
        TopologyBuilder into the template's expand() call — otherwise the binding layer is the
        only YAML-native place to express per-pair values and the feature is unreachable."""
        binding = RoleBinding(
            defaults={
                NodeRole.SPINE: "sonic-spine",
                NodeRole.LEAF: "sonic-leaf",
                NodeRole.HOST: "linux-netshoot",
            },
            template_params={
                "uplinks_per_spine_leaf_pair": {
                    "spine1": {"leaf1": 4, "leaf2": 4},
                    "spine2": {"leaf1": 4, "leaf2": 4},
                }
            },
        )
        builder = TopologyBuilder(
            profiles=_make_profiles(), binding=binding, platform="containerlab"
        )
        bound = builder.build(
            name="multiuplink",
            template=ClosTemplate(),
            params={"spines": 2, "leaves": 2, "hosts_per_leaf": 0},
        )
        spine_leaf = [
            lk
            for lk in bound.links
            if lk.src_node.startswith("spine") and lk.dst_node.startswith("leaf")
        ]
        assert len(spine_leaf) == 16  # 2 x 2 x 4

    def test_cli_params_override_binding_template_params(self):
        """CLI --params must take precedence when keys collide with binding.template_params."""
        binding = RoleBinding(
            defaults={
                NodeRole.SPINE: "sonic-spine",
                NodeRole.LEAF: "sonic-leaf",
                NodeRole.HOST: "linux-netshoot",
            },
            template_params={"uplinks_per_spine_leaf_pair": 4},
        )
        builder = TopologyBuilder(
            profiles=_make_profiles(), binding=binding, platform="containerlab"
        )
        bound = builder.build(
            name="cli-wins",
            template=ClosTemplate(),
            params={
                "spines": 2,
                "leaves": 2,
                "hosts_per_leaf": 0,
                "uplinks_per_spine_leaf_pair": 2,
            },
        )
        spine_leaf = [
            lk
            for lk in bound.links
            if lk.src_node.startswith("spine") and lk.dst_node.startswith("leaf")
        ]
        assert len(spine_leaf) == 8  # 2 x 2 x 2 (CLI 2 wins over binding 4)


class TestTopologyBuilder:
    def test_build_clos_4h(self):
        builder = TopologyBuilder(
            profiles=_make_profiles(), binding=_make_binding(), platform="containerlab"
        )
        bound = builder.build(
            name="clos-4h",
            template=ClosTemplate(),
            params={"spines": 2, "leaves": 2, "hosts_per_leaf": 2},
        )
        assert bound.name == "clos-4h"
        assert bound.platform == "containerlab"
        assert len(bound.nodes) == 8
        assert len(bound.hosts()) == 4

    def test_nodes_have_profiles(self):
        builder = TopologyBuilder(
            profiles=_make_profiles(), binding=_make_binding(), platform="containerlab"
        )
        bound = builder.build(
            name="t",
            template=ClosTemplate(),
            params={"spines": 2, "leaves": 2, "hosts_per_leaf": 1},
        )
        spine = next(n for n in bound.nodes if n.name == "spine1")
        assert spine.profile == "sonic-spine"
        assert spine.kind == "sonic"
        assert spine.nos_version == "202305"

    def test_interfaces_resolved(self):
        builder = TopologyBuilder(
            profiles=_make_profiles(), binding=_make_binding(), platform="containerlab"
        )
        bound = builder.build(
            name="t",
            template=ClosTemplate(),
            params={"spines": 2, "leaves": 2, "hosts_per_leaf": 1},
        )
        spine = next(n for n in bound.nodes if n.name == "spine1")
        assert len(spine.interfaces) == 2
        assert spine.interfaces[0].name == "eth1"
        assert spine.interfaces[1].name == "eth2"

    def test_interface_config_has_build_vars_resolved(self):
        builder = TopologyBuilder(
            profiles=_make_profiles(), binding=_make_binding(), platform="containerlab"
        )
        bound = builder.build(
            name="t",
            template=ClosTemplate(),
            params={"spines": 1, "leaves": 1, "hosts_per_leaf": 1},
        )
        spine = next(n for n in bound.nodes if n.name == "spine1")
        for _iface_name, cmds in spine.interface_config.items():
            for cmd in cmds:
                assert "{mtu}" not in cmd
                assert "{interface}" not in cmd

    def test_deploy_time_vars_preserved(self):
        builder = TopologyBuilder(
            profiles=_make_profiles(), binding=_make_binding(), platform="containerlab"
        )
        bound = builder.build(
            name="t",
            template=ClosTemplate(),
            params={"spines": 1, "leaves": 1, "hosts_per_leaf": 1},
        )
        spine = next(n for n in bound.nodes if n.name == "spine1")
        all_cmds = " ".join(cmd for cmds in spine.interface_config.values() for cmd in cmds)
        assert "{ip}" in all_cmds
        assert "{prefix_len}" in all_cmds

    def test_missing_profile_raises(self):
        builder = TopologyBuilder(
            profiles={"sonic-spine": _make_profiles()["sonic-spine"]},
            binding=_make_binding(),
            platform="containerlab",
        )
        with pytest.raises(BindingError, match="sonic-leaf"):
            builder.build(
                name="t",
                template=ClosTemplate(),
                params={"spines": 1, "leaves": 1, "hosts_per_leaf": 1},
            )

    def test_host_group_preserved(self):
        builder = TopologyBuilder(
            profiles=_make_profiles(), binding=_make_binding(), platform="containerlab"
        )
        bound = builder.build(
            name="t",
            template=ClosTemplate(),
            params={"spines": 1, "leaves": 2, "hosts_per_leaf": 1},
        )
        host1 = next(n for n in bound.nodes if n.name == "host1")
        host2 = next(n for n in bound.nodes if n.name == "host2")
        assert host1.group == "leaf1"
        assert host2.group == "leaf2"


class TestTopologyBuilderPhysicalPath:
    def test_physical_uses_matcher_for_names_and_host(self):
        from pathlib import Path

        from fabricgym._domain.fabric.inventory import PhysicalInventory

        FIX = Path(__file__).parent.parent.parent / "fixtures" / "inventories"
        inv = PhysicalInventory.load_yaml(FIX / "clos-2x2-4up.yaml")
        binding = RoleBinding(
            defaults={
                NodeRole.SPINE: "sonic-spine",
                NodeRole.LEAF: "sonic-leaf",
                NodeRole.HOST: "linux-netshoot",
            },
        )
        builder = TopologyBuilder(
            profiles=_make_profiles(), binding=binding, platform="physical", inventory=inv
        )
        bound = builder.build(
            name="phys",
            template=ClosTemplate(),
            params={"spines": 2, "leaves": 2, "hosts_per_leaf": 0},
        )
        spine1 = next(n for n in bound.nodes if n.name == "spine1")
        # Host plumbed from inventory cascade
        assert spine1.host == "spine-a.test.local"
        assert spine1.credential_ref == "sonic-admin"
        # Interface names match inventory port names (Ethernet96+ family)
        for iface in spine1.interfaces:
            assert iface.name.startswith("Ethernet")

    def test_physical_without_inventory_raises(self):
        builder = TopologyBuilder(
            profiles=_make_profiles(), binding=_make_binding(), platform="physical"
        )
        with pytest.raises(ValueError) as excinfo:
            builder.build(
                name="phys",
                template=ClosTemplate(),
                params={"spines": 2, "leaves": 2, "hosts_per_leaf": 0},
            )
        assert "inventory" in str(excinfo.value).lower()

    def test_virtual_path_unchanged_no_inventory(self):
        # Sanity: existing virtual path (no inventory passed) still works.
        builder = TopologyBuilder(
            profiles=_make_profiles(), binding=_make_binding(), platform="containerlab"
        )
        bound = builder.build(
            name="virt",
            template=ClosTemplate(),
            params={"spines": 2, "leaves": 2, "hosts_per_leaf": 1},
        )
        spine1 = next(n for n in bound.nodes if n.name == "spine1")
        assert spine1.host is None
        # Interface names are profile-derived (eth1/eth2 etc.)
        assert spine1.interfaces[0].name.startswith("eth")


def test_build_embeds_binding_label():
    """When binding_label is passed, it's stored on the resulting BoundTopology."""
    builder = TopologyBuilder(
        profiles=_make_profiles(),
        binding=_make_binding(),
        platform="containerlab",
        binding_label="all-linux",
    )
    bound = builder.build(
        name="t",
        template=ClosTemplate(),
        params={"spines": 1, "leaves": 1, "hosts_per_leaf": 0},
    )
    assert bound.binding == "all-linux"


def test_build_default_binding_label_is_none():
    """When binding_label is omitted, bound.binding is None (legacy-load shape)."""
    builder = TopologyBuilder(
        profiles=_make_profiles(),
        binding=_make_binding(),
        platform="containerlab",
    )
    bound = builder.build(
        name="t",
        template=ClosTemplate(),
        params={"spines": 1, "leaves": 1, "hosts_per_leaf": 0},
    )
    assert bound.binding is None


class TestLldpAdvisoryStamping:
    """Profile-declared lldp_advisory flows onto BoundNode at build time —
    the drift checker keys off the bound flag, so a silently dropped stamp
    would turn chassis-link warnings back into hard deploy failures."""

    def test_profile_flag_flows_to_bound_node(self):
        profiles = _make_profiles()
        profiles["sonic-spine"] = profiles["sonic-spine"].model_copy(update={"lldp_advisory": True})
        builder = TopologyBuilder(
            profiles=profiles, binding=_make_binding(), platform="containerlab"
        )
        bound = builder.build(
            name="t",
            template=ClosTemplate(),
            params={"spines": 1, "leaves": 1, "hosts_per_leaf": 0},
        )
        spine1 = next(n for n in bound.nodes if n.name == "spine1")
        leaf1 = next(n for n in bound.nodes if n.name == "leaf1")
        assert spine1.lldp_advisory is True
        assert leaf1.lldp_advisory is None


class TestL1SpeedModeCascade:
    """Cascade resolution: inventory override beats profile default at bind time.

    Wired through `TopologyBuilder._resolve_l1_speed_mode` so the matched
    `InventoryNode.l1_speed_mode` (when present) wins over `DeviceProfile.l1_speed_mode`.
    """

    def _profiles_with_speed(self, speed: str | None) -> dict[str, DeviceProfile]:
        profiles = _make_profiles()
        profiles["sonic-spine"] = profiles["sonic-spine"].model_copy(
            update={"l1_speed_mode": speed}
        )
        return profiles

    def test_profile_default_flows_to_bound_interface_when_no_inventory_override(self):
        from pathlib import Path

        from fabricgym._domain.fabric.inventory import PhysicalInventory

        FIX = Path(__file__).parent.parent.parent / "fixtures" / "inventories"
        inv = PhysicalInventory.load_yaml(FIX / "clos-2x2-4up.yaml")
        builder = TopologyBuilder(
            profiles=self._profiles_with_speed("100g_pam4_rs_fec"),
            binding=_make_binding(),
            platform="physical",
            inventory=inv,
        )
        bound = builder.build(
            name="phys",
            template=ClosTemplate(),
            params={"spines": 2, "leaves": 2, "hosts_per_leaf": 0},
        )
        spine1 = next(n for n in bound.nodes if n.name == "spine1")
        assert spine1.interfaces  # sanity
        for iface in spine1.interfaces:
            assert iface.l1_speed_mode == "100g_pam4_rs_fec"

    def test_inventory_override_beats_profile_default(self, tmp_path):
        from pathlib import Path

        from fabricgym._domain.fabric.inventory import PhysicalInventory

        FIX = Path(__file__).parent.parent.parent / "fixtures" / "inventories"
        src = (FIX / "clos-2x2-4up.yaml").read_text()
        # spine-a (lex-first spine, matches template spine1) gets an override.
        override = src.replace(
            "spine-a: { role: spine, host: spine-a.test.local }",
            "spine-a: { role: spine, host: spine-a.test.local, l1_speed_mode: 200g_pam4 }",
        )
        inv_path = tmp_path / "with-override.yaml"
        inv_path.write_text(override)
        inv = PhysicalInventory.load_yaml(inv_path)
        builder = TopologyBuilder(
            profiles=self._profiles_with_speed("100g_pam4_rs_fec"),
            binding=_make_binding(),
            platform="physical",
            inventory=inv,
        )
        bound = builder.build(
            name="phys",
            template=ClosTemplate(),
            params={"spines": 2, "leaves": 2, "hosts_per_leaf": 0},
        )
        spine1 = next(n for n in bound.nodes if n.name == "spine1")
        for iface in spine1.interfaces:
            assert iface.l1_speed_mode == "200g_pam4"
        # spine2 has no inventory override -> profile default still wins.
        spine2 = next(n for n in bound.nodes if n.name == "spine2")
        for iface in spine2.interfaces:
            assert iface.l1_speed_mode == "100g_pam4_rs_fec"
