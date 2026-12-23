import yaml

from fabricgym._domain.fabric.bound import BoundInterface, BoundLink, BoundNode, BoundTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.platform import AddressingConfig, KindMapping, PlatformMapping
from fabricgym._infrastructure.fabric.addressing import AddressAllocator
from fabricgym._infrastructure.fabric.containerlab_renderer import ContainerlabRenderer
from tests.platform_helpers import ROLE_DEFAULTS, shipped_platform_data


def _make_platform() -> PlatformMapping:
    return PlatformMapping(
        role_defaults=ROLE_DEFAULTS,
        name="containerlab",
        addressing=AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/16",
            host_base="10.1.0.0/16",
            fabric_prefix=31,
            host_prefix=24,
        ),
        kind_mappings={
            "sonic": KindMapping(
                image_template="docker-sonic-vs:{nos_version}",
                config_method="exec",
                telemetry="none",
                boot_delay=60,
            ),
            "linux": KindMapping(
                image_template="nicolaka/netshoot:latest", config_method="exec", telemetry="none"
            ),
        },
    )


def _make_bound_topo() -> BoundTopology:
    return BoundTopology(
        name="test-clos",
        template="clos",
        params={"spines": 1, "leaves": 1, "hosts_per_leaf": 1},
        platform="containerlab",
        nodes=[
            BoundNode(
                name="spine1",
                role=NodeRole.SPINE,
                tier=1,
                profile="sonic-spine",
                kind="sonic",
                nos_version="202305",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth1")
                ],
                global_config=["sysctl -w net.ipv4.ip_forward=1"],
                interface_config={"eth1": ["ip addr add {ip}/{prefix_len} dev eth1"]},
                defaults={"mtu": 9000},
            ),
            BoundNode(
                name="leaf1",
                role=NodeRole.LEAF,
                tier=0,
                profile="sonic-leaf",
                kind="sonic",
                nos_version="202305",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="spine1", peer_port="eth1"),
                    BoundInterface(name="eth2", port_index=2, peer="host1", peer_port="eth1"),
                ],
                global_config=[],
                interface_config={
                    "eth1": ["ip addr add {ip}/{prefix_len} dev eth1"],
                    "eth2": ["ip addr add {ip}/{prefix_len} dev eth2"],
                },
                defaults={"mtu": 9000},
            ),
            BoundNode(
                name="host1",
                role=NodeRole.HOST,
                tier=-1,
                group="leaf1",
                profile="linux-netshoot",
                kind="linux",
                nos_version="latest",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth2")
                ],
                global_config=[],
                interface_config={"eth1": ["ip addr add {ip}/{prefix_len} dev eth1"]},
                defaults={"mtu": 1500},
            ),
        ],
        links=[
            BoundLink(src_node="spine1", src_port="eth1", dst_node="leaf1", dst_port="eth1"),
            BoundLink(src_node="leaf1", src_port="eth2", dst_node="host1", dst_port="eth1"),
        ],
    )


def _make_plan(platform: PlatformMapping, bound: BoundTopology):
    return AddressAllocator(platform.addressing).allocate(bound)


class TestContainerlabRenderer:
    def test_render_produces_valid_yaml(self):
        platform = _make_platform()
        bound = _make_bound_topo()
        renderer = ContainerlabRenderer(platform)
        parsed = yaml.safe_load(renderer.render(bound, _make_plan(platform, bound)))
        assert "name" in parsed
        assert "topology" in parsed
        assert "nodes" in parsed["topology"]
        assert "links" in parsed["topology"]

    def test_nodes_have_images(self):
        platform = _make_platform()
        bound = _make_bound_topo()
        parsed = yaml.safe_load(
            ContainerlabRenderer(platform).render(bound, _make_plan(platform, bound))
        )
        assert parsed["topology"]["nodes"]["spine1"]["image"] == "docker-sonic-vs:202305"

    def test_links_use_endpoint_format(self):
        platform = _make_platform()
        bound = _make_bound_topo()
        parsed = yaml.safe_load(
            ContainerlabRenderer(platform).render(bound, _make_plan(platform, bound))
        )
        links = parsed["topology"]["links"]
        assert len(links) == 2
        assert "endpoints" in links[0]

    def test_exec_commands_have_resolved_ips(self):
        platform = _make_platform()
        bound = _make_bound_topo()
        parsed = yaml.safe_load(
            ContainerlabRenderer(platform).render(bound, _make_plan(platform, bound))
        )
        for _node_name, node_cfg in parsed["topology"]["nodes"].items():
            for cmd in node_cfg.get("exec", []):
                assert "{ip}" not in cmd
                assert "{prefix_len}" not in cmd

    def test_verbatim_node_emits_startup_config_and_skips_managed_path(self):
        platform = _make_platform()
        bound = _make_bound_topo()
        leaf = next(n for n in bound.nodes if n.name == "leaf1")
        bound.nodes[bound.nodes.index(leaf)] = leaf.model_copy(
            update={
                "config_mode": "verbatim",
                "config_source": "/abs/path/f.configs/leaf1.cfg",
            }
        )
        parsed = yaml.safe_load(
            ContainerlabRenderer(platform).render(bound, _make_plan(platform, bound))
        )
        leaf_cfg = parsed["topology"]["nodes"]["leaf1"]
        assert leaf_cfg["startup-config"] == "/abs/path/f.configs/leaf1.cfg"
        assert "exec" not in leaf_cfg
        # Managed nodes are unaffected by leaf1's verbatim config.
        assert "startup-config" not in parsed["topology"]["nodes"]["spine1"]
        assert parsed["topology"]["nodes"]["spine1"]["exec"]

    def test_boot_commands_run_after_the_boot_delay_and_before_the_node_config(self):
        platform = _make_platform()
        sonic = platform.kind_mappings["sonic"].model_copy(
            update={"boot_commands": ["sh -c 'mkdir -p /etc/sonic'", "true"]}
        )
        platform = platform.model_copy(
            update={"kind_mappings": {**platform.kind_mappings, "sonic": sonic}}
        )
        bound = _make_bound_topo()
        parsed = yaml.safe_load(
            ContainerlabRenderer(platform).render(bound, _make_plan(platform, bound))
        )
        spine_exec = parsed["topology"]["nodes"]["spine1"]["exec"]
        assert spine_exec[:3] == ["sleep 60", "sh -c 'mkdir -p /etc/sonic'", "true"]
        assert spine_exec[3] == "sysctl -w net.ipv4.ip_forward=1"
        # Another kind's nodes get none of them.
        assert "true" not in parsed["topology"]["nodes"]["host1"]["exec"]


def _sonic_lane_platform_and_bound():
    """SONiC ports named Ethernet{0,4,...} in configs, wired as eth{1,2,...}."""
    platform = _make_platform()
    sonic = platform.kind_mappings["sonic"].model_copy(update={"endpoint_format": "eth{index}"})
    platform = platform.model_copy(
        update={"kind_mappings": {**platform.kind_mappings, "sonic": sonic}}
    )
    bound = _make_bound_topo()
    rename = {"spine1": {"eth1": "Ethernet0"}, "leaf1": {"eth1": "Ethernet0", "eth2": "Ethernet4"}}
    nodes = []
    for n in bound.nodes:
        names = rename.get(n.name, {})
        ifaces = [
            i.model_copy(
                update={
                    "name": names.get(i.name, i.name),
                    "peer_port": rename.get(i.peer, {}).get(i.peer_port, i.peer_port),
                }
            )
            for i in n.interfaces
        ]
        cfg = {
            names.get(k, k): [c.replace(k, names.get(k, k)) for c in v]
            for k, v in n.interface_config.items()
        }
        nodes.append(n.model_copy(update={"interfaces": ifaces, "interface_config": cfg}))
    links = [
        BoundLink(src_node="spine1", src_port="Ethernet0", dst_node="leaf1", dst_port="Ethernet0"),
        BoundLink(src_node="leaf1", src_port="Ethernet4", dst_node="host1", dst_port="eth1"),
    ]
    return platform, bound.model_copy(update={"nodes": nodes, "links": links})


def test_endpoint_format_names_link_endpoints_by_port_position():
    from fabricgym._infrastructure.fabric.containerlab_renderer import clab_endpoint_names

    platform, bound = _sonic_lane_platform_and_bound()
    parsed = yaml.safe_load(
        ContainerlabRenderer(platform).render(bound, _make_plan(platform, bound))
    )
    endpoints = [lk["endpoints"] for lk in parsed["topology"]["links"]]
    assert endpoints == [["spine1:eth1", "leaf1:eth1"], ["leaf1:eth2", "host1:eth1"]]
    # Node config keeps the NOS names.
    assert any("Ethernet4" in c for c in parsed["topology"]["nodes"]["leaf1"]["exec"])
    # Only renamed ports are listed.
    assert clab_endpoint_names(bound, platform) == {
        "spine1": {"Ethernet0": "eth1"},
        "leaf1": {"Ethernet0": "eth1", "Ethernet4": "eth2"},
    }


def test_shipped_containerlab_sonic_wires_ports_as_ethn():
    from pathlib import Path

    repo = Path(__file__).resolve().parents[4]
    raw = shipped_platform_data("containerlab")
    mapping = PlatformMapping.model_validate(raw)
    assert mapping.kind_mappings["sonic"].endpoint_format == "eth{index}"
    assert all(
        km.endpoint_format is None
        for k, km in mapping.kind_mappings.items()
        if k not in ("sonic", "sonic-vm")
    )


def _links_with_mtus(spine_mtu, leaf_mtu, host_mtu):
    platform = _make_platform()
    bound = _make_bound_topo()
    mtus = {"spine1": spine_mtu, "leaf1": leaf_mtu, "host1": host_mtu}
    nodes = []
    for n in bound.nodes:
        defaults = {k: v for k, v in n.defaults.items() if k != "mtu"}
        if mtus[n.name] is not None:
            defaults["mtu"] = mtus[n.name]
        nodes.append(n.model_copy(update={"defaults": defaults}))
    bound = bound.model_copy(update={"nodes": nodes})
    parsed = yaml.safe_load(
        ContainerlabRenderer(platform).render(bound, _make_plan(platform, bound))
    )
    return parsed["topology"]["links"]


def test_each_link_gets_the_smaller_of_its_endpoints_mtu():
    spine_leaf, leaf_host = _links_with_mtus(9100, 9100, 1500)
    assert spine_leaf["mtu"] == 9100
    assert leaf_host["mtu"] == 1500


def test_a_link_with_one_declared_mtu_takes_it():
    spine_leaf, leaf_host = _links_with_mtus(None, 9100, None)
    assert spine_leaf["mtu"] == 9100
    assert leaf_host["mtu"] == 9100


def test_a_link_with_no_declared_mtu_leaves_containerlabs_default():
    spine_leaf, leaf_host = _links_with_mtus(None, None, None)
    assert "mtu" not in spine_leaf and "mtu" not in leaf_host


def test_shipped_containerlab_sonic_links_the_frr_config_dir():
    """docker-sonic-vs has /etc/frr but no /etc/sonic/frr, the path the shared
    FRR template writes to (the host dir a physical switch bind-mounts)."""
    from pathlib import Path

    repo = Path(__file__).resolve().parents[4]
    raw = shipped_platform_data("containerlab")
    mapping = PlatformMapping.model_validate(raw)
    assert mapping.kind_mappings["sonic"].boot_commands == [
        "sh -c 'mkdir -p /etc/sonic && ln -sfn /etc/frr /etc/sonic/frr'"
    ]


def test_frr_template_starts_bgpd_only_where_it_is_not_running():
    """The single-container SONiC image ships bgpd with autostart off; a
    physical switch runs it already. The start is guarded, and tied to the
    FRR template so a BIRD node (which binds TCP 179 itself) never starts it."""
    from pathlib import Path

    from fabricgym._domain.fabric.config_template import ConfigTemplate

    repo = Path(__file__).resolve().parents[4]
    tmpl = ConfigTemplate.load_by_name("frr-bgp", [repo / "fabric"])
    assert tmpl.start_command is not None
    guard = "pgrep -x bgpd >/dev/null || ! command -v supervisorctl >/dev/null"
    assert f"({guard} || supervisorctl start bgpd) && vtysh -f" in tmpl.start_command
    bird = ConfigTemplate.load_by_name("bird-bgp", [repo / "fabric"])
    assert "bgpd" not in (bird.start_command or "")


class TestOwnershipLabels:
    """The installation's labels go on every node via `topology.defaults.labels`,
    so cleanup can tell this installation's labs from anyone else's."""

    def test_labels_are_stamped_on_topology_defaults(self):
        platform = _make_platform()
        bound = _make_bound_topo()
        labels = {"fabricgym.bootstrap": "/home/me/.fabricgym", "fabricgym.user": "me"}
        parsed = yaml.safe_load(
            ContainerlabRenderer(platform)
            .render_full(bound, _make_plan(platform, bound), labels=labels)
            .clab_yaml
        )
        assert parsed["topology"]["defaults"] == {"labels": labels}

    def test_no_labels_renders_no_defaults(self):
        platform = _make_platform()
        bound = _make_bound_topo()
        parsed = yaml.safe_load(
            ContainerlabRenderer(platform).render(bound, _make_plan(platform, bound))
        )
        assert "defaults" not in parsed["topology"]
