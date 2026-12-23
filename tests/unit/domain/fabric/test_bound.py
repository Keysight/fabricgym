from fabricgym._domain.fabric.bound import BoundInterface, BoundLink, BoundNode, BoundTopology
from fabricgym._domain.fabric.gnmi import GnmiConfig, GnmiTlsMode
from fabricgym._domain.fabric.graph import NodeRole


class TestBoundNode:
    def test_create_bound_node(self):
        node = BoundNode(
            name="spine1",
            role=NodeRole.SPINE,
            tier=1,
            group=None,
            profile="sonic-spine",
            kind="sonic",
            nos_version="202305",
            interfaces=[
                BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth1"),
                BoundInterface(name="eth2", port_index=2, peer="leaf2", peer_port="eth1"),
            ],
            global_config=[],
            interface_config={"eth1": ["ip addr add {ip}/{prefix_len} dev eth1"]},
            startup_config_template=None,
            defaults={"mtu": 9000},
        )
        assert node.name == "spine1"
        assert len(node.interfaces) == 2

    def test_gnmi_field_optional(self):
        node = BoundNode(
            name="sw1",
            role=NodeRole.LEAF,
            tier=0,
            profile="p",
            kind="sonic",
            nos_version="20241211",
            interfaces=[BoundInterface(name="Eth1", port_index=1, peer="h1", peer_port="port1")],
        )
        assert node.gnmi is None

    def test_gnmi_field_round_trips(self):
        node = BoundNode(
            name="sw1",
            role=NodeRole.LEAF,
            tier=0,
            profile="p",
            kind="sonic",
            nos_version="20241211",
            interfaces=[BoundInterface(name="Eth1", port_index=1, peer="h1", peer_port="port1")],
            gnmi=GnmiConfig(
                port=50051,
                tls_mode=GnmiTlsMode.MTLS_SKIP_VERIFY,
                credential_ref="lab-mtls",
            ),
        )
        rt = BoundNode.model_validate(node.model_dump(mode="json"))
        assert rt.gnmi is not None
        assert rt.gnmi.port == 50051
        assert rt.gnmi.tls_mode == GnmiTlsMode.MTLS_SKIP_VERIFY
        assert rt.gnmi.credential_ref == "lab-mtls"


class TestBoundTopology:
    def test_create_and_serialize(self):
        topo = BoundTopology(
            name="clos-4h-sonic",
            template="clos",
            params={"spines": 2, "leaves": 2, "hosts_per_leaf": 2},
            platform="containerlab",
            nodes=[
                BoundNode(
                    name="host1",
                    role=NodeRole.HOST,
                    tier=-1,
                    group="leaf1",
                    profile="linux-netshoot",
                    kind="linux",
                    nos_version="latest",
                    interfaces=[
                        BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth3")
                    ],
                    global_config=[],
                    interface_config={"eth1": ["ip addr add {ip}/{prefix_len} dev eth1"]},
                    defaults={"mtu": 1500},
                ),
            ],
            links=[BoundLink(src_node="leaf1", src_port="eth3", dst_node="host1", dst_port="eth1")],
        )
        assert topo.name == "clos-4h-sonic"
        assert topo.platform == "containerlab"

    def test_hosts_property(self):
        nodes = [
            BoundNode(
                name="spine1",
                role=NodeRole.SPINE,
                tier=1,
                profile="s",
                kind="sonic",
                nos_version="1",
                interfaces=[],
                global_config=[],
                interface_config={},
                defaults={},
            ),
            BoundNode(
                name="host1",
                role=NodeRole.HOST,
                tier=-1,
                group="leaf1",
                profile="l",
                kind="linux",
                nos_version="1",
                interfaces=[],
                global_config=[],
                interface_config={},
                defaults={},
            ),
        ]
        topo = BoundTopology(
            name="t", template="clos", params={}, platform="clab", nodes=nodes, links=[]
        )
        assert len(topo.hosts()) == 1
        assert topo.hosts()[0].name == "host1"

    def test_round_trip_yaml(self, tmp_path):
        topo = BoundTopology(
            name="test",
            template="clos",
            params={"spines": 2},
            platform="containerlab",
            nodes=[],
            links=[],
        )
        path = tmp_path / "test.yaml"
        topo.save_yaml(path)
        loaded = BoundTopology.load_yaml(path)
        assert loaded.name == "test"
        assert loaded.params == {"spines": 2}


class TestBoundNodeHostField:
    def test_host_field_accepts_dns_name(self):
        from fabricgym._domain.fabric.bound import BoundNode
        from fabricgym._domain.fabric.graph import NodeRole

        node = BoundNode(
            name="spine1",
            role=NodeRole.SPINE,
            tier=1,
            profile="sonic-spine-frr",
            kind="sonic",
            nos_version="202012",
            interfaces=[],
            host="spine-a.test.local",
        )
        assert node.host == "spine-a.test.local"


def test_bound_interface_carries_l1_speed_mode():
    iface = BoundInterface(
        name="1.1.1",
        port_index=1,
        peer="leaf-a",
        peer_port="Ethernet0",
        l1_speed_mode="100g_pam4_rs_fec",
    )
    assert iface.l1_speed_mode == "100g_pam4_rs_fec"


def test_bound_interface_l1_speed_mode_optional():
    iface = BoundInterface(
        name="Ethernet0",
        port_index=1,
        peer="leaf-a",
        peer_port="Ethernet0",
    )
    assert iface.l1_speed_mode is None
