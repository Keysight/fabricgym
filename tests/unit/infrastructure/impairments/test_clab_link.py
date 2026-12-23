import pytest

from fabricgym._domain.fabric.deployed import (
    DeployedInterface,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.impairments.spec import ImpairmentSpec
from fabricgym._infrastructure.impairments.clab_link import ClabLink, clab_link_definition

pytestmark = pytest.mark.unit


class FakeNode:
    def __init__(self, admin_up=True):
        self.admin_up = admin_up
        self.cmds: list[str] = []

    def run(self, cmd: str) -> str:
        self.cmds.append(cmd)
        if cmd.startswith("ip link set eth1 down"):
            self.admin_up = False
        elif cmd.startswith("ip link set eth1 up"):
            self.admin_up = True
        elif cmd.startswith("cat /sys/class/net/eth1/flags"):
            return "0x1003" if self.admin_up else "0x1002"
        elif cmd.startswith("cat /sys/class/net/eth1/operstate"):
            return "up" if self.admin_up else "down"
        return ""


def _clab_topology() -> DeployedTopology:
    node = DeployedNode(
        name="leaf1",
        role=NodeRole.LEAF,
        tier=0,
        profile="adhoc",
        kind="linux",
        nos_version="unknown",
        control_address="192.0.2.1",
        interfaces=[DeployedInterface(name="eth1", peer="host1", peer_port="eth1")],
        executor=ExecutorConfig(type="docker", container_id="c1"),  # type: ignore[call-arg]
    )
    return DeployedTopology(
        name="t1",
        state=DeploymentState.DEPLOYED,
        platform="containerlab",
        nodes=[node],
        links=[],
    )


def test_inject_restore_verify_round_trip():
    node = FakeNode()
    link = ClabLink("c1", "eth1", run=node.run)
    link.inject()
    assert node.admin_up is False
    assert link.restore_spec() == {
        "container_id": "c1",
        "interface": "eth1",
        "prior_admin_up": True,
    }
    link.restore()
    link.verify()
    assert node.admin_up is True


def test_prepare_reads_prior_state_before_inject():
    node = FakeNode(admin_up=True)
    link = ClabLink("c1", "eth1", run=node.run)
    link.prepare()
    assert link.restore_spec()["prior_admin_up"] is True
    assert node.admin_up is True  # read-only
    link.inject()
    assert link.restore_spec()["prior_admin_up"] is True


def test_restore_is_idempotent_and_respects_prior_down():
    node = FakeNode(admin_up=False)
    link = ClabLink("c1", "eth1", run=node.run)
    link.inject()
    link.restore()
    assert node.admin_up is False  # was down before inject: stays down
    link.verify()


def test_restore_without_prior_state_leaves_unimpaired_link_up():
    node = FakeNode(admin_up=True)
    link = ClabLink("c1", "eth1", prior_admin_up=None, run=node.run)
    link.restore()
    link.verify()
    assert node.admin_up is True


def test_from_restore_spec_rebuilds():
    node = FakeNode(admin_up=False)
    link = clab_link_definition.from_restore_spec(
        {"container_id": "c1", "interface": "eth1", "prior_admin_up": True}, None
    )
    link._run = node.run  # type: ignore[attr-defined]
    link.restore()
    link.verify()
    assert node.admin_up is True


def _spec(target, params=None):
    return ImpairmentSpec(name="x", kind="clab-link", target=target, params=params or {})


def test_validate_target():
    topo = _clab_topology()
    good = {"node": "leaf1", "interface": "eth1"}
    errs = clab_link_definition.validate(_spec(good), topo)
    assert errs == []
    assert any(
        "not in" in e
        for e in clab_link_definition.validate(_spec({"node": "nope", "interface": "eth1"}), topo)
    )
    assert any("needs" in e for e in clab_link_definition.validate(_spec({"node": "leaf1"}), topo))
    assert any(
        "takes no params" in e for e in clab_link_definition.validate(_spec(good, {"x": 1}), topo)
    )
    assert any(
        "not a fabric link" in e
        for e in clab_link_definition.validate(_spec({"node": "leaf1", "interface": "eth9"}), topo)
    )


def test_verify_times_out():
    class Stuck(FakeNode):
        def run(self, cmd):
            out = super().run(cmd)
            return "down" if "operstate" in cmd else out

    node = Stuck()
    link = ClabLink("c1", "eth1", run=node.run, verify_timeout_s=0.05)
    link.inject()
    link.restore()
    with pytest.raises(TimeoutError):
        link.verify()


def test_a_renamed_endpoint_is_actuated_by_its_container_side_name():
    """docker-sonic-vs nodes keep their NOS port names (Ethernet0) in the
    deployed topology but are wired by containerlab as eth1; the deployer
    records the mapping and clab-link acts on the veth."""
    from types import SimpleNamespace

    from fabricgym._infrastructure.impairments.clab_link import _factory

    topo = _clab_topology()
    node = topo.nodes[0].model_copy(
        update={
            "kind": "sonic",
            "interfaces": [DeployedInterface(name="Ethernet0", peer="host1", peer_port="eth1")],
        }
    )
    topo = topo.model_copy(
        update={
            "nodes": [node],
            "platform_stash": {"containerlab": {"endpoints": {"leaf1": {"Ethernet0": "eth1"}}}},
        }
    )
    spec = _spec({"node": "leaf1", "interface": "Ethernet0"})
    assert clab_link_definition.validate(spec, topo) == []
    link = _factory(spec, SimpleNamespace(topology=topo))
    assert (link.container_id, link.interface) == ("c1", "eth1")
