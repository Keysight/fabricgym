"""DeclaredAddressing — the declared-intent block on deployed topologies."""

import ipaddress

from fabricgym._domain.fabric.deployed import (
    DeclaredAddressing,
    DeclaredLinkAddress,
    DeclaredSvi,
    DeployedTopology,
    DeploymentState,
)


def _block() -> DeclaredAddressing:
    return DeclaredAddressing(
        links=[
            DeclaredLinkAddress(node="host1", interface="1.1", ip="192.168.3.2", prefix_len=24),
            DeclaredLinkAddress(node="host2", interface="3.4", ip="192.168.3.3", prefix_len=24),
        ],
        svis=[DeclaredSvi(node="switch1", vlan=3, ip="192.168.3.1", prefix_len=24, tagged=False)],
    )


def test_link_for_hit_and_miss():
    block = _block()
    hit = block.link_for("host1", "1.1")
    assert hit is not None and hit.ip == "192.168.3.2"
    assert block.link_for("host1", "9.9") is None
    assert block.link_for("nope", "1.1") is None


def test_svi_subnet():
    svi = _block().svis[0]
    assert svi.subnet() == ipaddress.ip_network("192.168.3.0/24")


def test_deployed_topology_addressing_defaults_to_none(tmp_path):
    topo = DeployedTopology(
        name="t", state=DeploymentState.DEPLOYED, platform="physical-l2", nodes=[], links=[]
    )
    assert topo.addressing is None
    path = tmp_path / "t.yaml"
    topo.save_yaml(path)
    assert "addressing" not in path.read_text()  # exclude_none omits it


def test_addressing_round_trips(tmp_path):
    topo = DeployedTopology(
        name="t",
        state=DeploymentState.DEPLOYED,
        platform="physical-l2",
        nodes=[],
        links=[],
        addressing=_block(),
    )
    path = tmp_path / "t.yaml"
    topo.save_yaml(path)
    loaded = DeployedTopology.load_yaml(path)
    assert loaded.addressing == _block()
