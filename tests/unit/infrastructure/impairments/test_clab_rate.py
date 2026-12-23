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
from fabricgym._infrastructure.impairments.clab_rate import ClabRate, clab_rate_definition

pytestmark = pytest.mark.unit

DEFAULT = "qdisc noqueue 0: root refcnt 2"


class FakeNode:
    """A container's eth1 root qdisc, driven by the tc commands the adapter sends."""

    def __init__(self, root: str = DEFAULT):
        self.root = root
        self.cmds: list[str] = []

    def run(self, cmd: str) -> str:
        self.cmds.append(cmd)
        if cmd == "tc qdisc show dev eth1 root":
            return self.root
        if cmd.startswith("tc qdisc replace dev eth1 root tbf "):
            rate = cmd.split(" rate ")[1].split()[0]
            self.root = f"qdisc tbf 8001: root refcnt 2 rate {rate} burst 1Mb lat 50ms"
            return ""
        if cmd == "tc qdisc del dev eth1 root":
            if " 0: " in self.root:
                raise RuntimeError("Error: Cannot delete qdisc with handle of zero.")
            self.root = DEFAULT
            return ""
        raise AssertionError(f"unexpected command: {cmd}")


def _rate(node: FakeNode, rate: str = "1gbit", **kw) -> ClabRate:
    return ClabRate("c1", "eth1", rate, run=node.run, **kw)


def test_inject_caps_the_interface_and_restore_returns_the_default():
    node = FakeNode()
    cap = _rate(node)
    record = cap.inject()
    assert " tbf " in node.root and "rate 1gbit" in node.root
    assert record.detail == "tbf rate 1gbit burst 1000000 latency 50ms"
    cap.restore()
    cap.verify()
    assert node.root == DEFAULT


@pytest.mark.parametrize(
    ("rate", "burst"),
    [
        ("1gbit", 1_000_000),  # 8 ms of traffic
        ("10gbit", 10_000_000),
        ("100mbit", 262_144),  # the floor: 8 ms would be below one GSO burst's headroom
        ("1.5gbit", 1_500_000),
    ],
)
def test_burst_is_eight_milliseconds_of_traffic_with_a_floor(rate, burst):
    node = FakeNode()
    _rate(node, rate).inject()
    assert f" burst {burst} " in node.cmds[-1]


def test_restore_spec_is_self_sufficient():
    node = FakeNode()
    cap = _rate(node)
    cap.prepare()
    assert cap.restore_spec() == {"container_id": "c1", "interface": "eth1", "rate": "1gbit"}
    assert node.root == DEFAULT  # prepare is read-only


def test_restore_is_idempotent():
    node = FakeNode()
    cap = _rate(node)
    cap.inject()
    cap.restore()
    cap.restore()
    cap.verify()
    assert node.root == DEFAULT


def test_inject_refuses_an_interface_that_already_has_a_root_qdisc():
    """A prior qdisc cannot be put back faithfully, so it is never replaced."""
    node = FakeNode(root="qdisc netem 8002: root refcnt 2 limit 1000 delay 5ms")
    with pytest.raises(RuntimeError, match="netem"):
        _rate(node).inject()
    assert "netem" in node.root


def test_restore_never_deletes_a_qdisc_it_did_not_add():
    node = FakeNode()
    cap = _rate(node)
    cap.inject()
    node.root = "qdisc netem 8002: root refcnt 2 limit 1000 delay 5ms"  # someone else's
    with pytest.raises(RuntimeError, match="netem"):
        cap.restore()
    assert "netem" in node.root


def test_from_restore_spec_rebuilds_and_restores():
    node = FakeNode(root="qdisc tbf 8001: root refcnt 2 rate 1Gbit burst 1Mb lat 50ms")
    cap = clab_rate_definition.from_restore_spec(
        {"container_id": "c1", "interface": "eth1", "rate": "1gbit"}, None
    )
    cap._run = node.run  # type: ignore[attr-defined]
    cap.restore()
    cap.verify()
    assert node.root == DEFAULT


def test_verify_times_out_while_the_cap_is_still_there():
    node = FakeNode()
    cap = _rate(node, verify_timeout_s=0.05)
    cap.inject()
    with pytest.raises(TimeoutError, match="tbf"):
        cap.verify()


def _clab_topology() -> DeployedTopology:
    node = DeployedNode(
        name="leaf1",
        role=NodeRole.LEAF,
        tier=0,
        profile="adhoc",
        kind="linux",
        nos_version="unknown",
        control_address="192.0.2.1",
        interfaces=[DeployedInterface(name="eth1", peer="spine1", peer_port="eth1")],
        executor=ExecutorConfig(type="docker", container_id="c1"),  # type: ignore[call-arg]
    )
    return DeployedTopology(
        name="t1", state=DeploymentState.DEPLOYED, platform="containerlab", nodes=[node], links=[]
    )


def _spec(target, params):
    return ImpairmentSpec(name="x", kind="clab-rate", target=target, params=params)


GOOD = {"node": "leaf1", "interface": "eth1"}


def test_validate_accepts_a_rate():
    assert clab_rate_definition.validate(_spec(GOOD, {"rate": "1gbit"}), _clab_topology()) == []


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({}, "needs params.rate"),
        ({"rate": "1G"}, "rate '1G'"),
        ({"rate": "0gbit"}, "rate '0gbit'"),
        ({"rate": 1000}, "rate '1000'"),
        ({"rate": "1gbit", "burst": "1mb"}, "unknown params: burst"),
    ],
)
def test_validate_rejects_bad_params(params, message):
    errors = clab_rate_definition.validate(_spec(GOOD, params), _clab_topology())
    assert any(message in e for e in errors), errors


def test_validate_checks_the_target_as_clab_link_does():
    topo = _clab_topology()
    ok = {"rate": "1gbit"}
    assert any(
        "not in" in e
        for e in clab_rate_definition.validate(
            _spec({"node": "nope", "interface": "eth1"}, ok), topo
        )
    )
    assert any(
        "needs interface" in e
        for e in clab_rate_definition.validate(_spec({"node": "leaf1"}, ok), topo)
    )
    assert any(
        "not a containerlab node" in e
        for e in clab_rate_definition.validate(
            _spec(GOOD, ok), topo.model_copy(update={"platform": "physical"})
        )
    )
    assert any(
        "not a fabric link" in e
        for e in clab_rate_definition.validate(
            _spec({"node": "leaf1", "interface": "eth9"}, ok), topo
        )
    )


def test_preflight_refuses_an_interface_with_a_root_qdisc(monkeypatch):
    from types import SimpleNamespace

    from fabricgym._infrastructure.impairments import clab_rate

    node = FakeNode(root="qdisc netem 8002: root refcnt 2 limit 1000 delay 5ms")
    monkeypatch.setattr(clab_rate, "_docker_runner", lambda container_id: node.run)
    problems = clab_rate_definition.preflight(  # type: ignore[misc]
        _spec(GOOD, {"rate": "1gbit"}), SimpleNamespace(topology=_clab_topology())
    )
    assert problems and "netem" in problems[0]


def test_preflight_passes_on_the_default_qdisc(monkeypatch):
    from types import SimpleNamespace

    from fabricgym._infrastructure.impairments import clab_rate

    node = FakeNode()
    monkeypatch.setattr(clab_rate, "_docker_runner", lambda container_id: node.run)
    problems = clab_rate_definition.preflight(  # type: ignore[misc]
        _spec(GOOD, {"rate": "1gbit"}), SimpleNamespace(topology=_clab_topology())
    )
    assert problems == []
    assert node.cmds == ["tc qdisc show dev eth1 root"]  # read-only


def test_a_renamed_endpoint_is_shaped_by_its_container_side_name():
    from types import SimpleNamespace

    from fabricgym._infrastructure.impairments.clab_rate import _factory

    topo = _clab_topology()
    node = topo.nodes[0].model_copy(
        update={
            "kind": "sonic",
            "interfaces": [DeployedInterface(name="Ethernet0", peer="spine1", peer_port="eth1")],
        }
    )
    topo = topo.model_copy(
        update={
            "nodes": [node],
            "platform_stash": {"containerlab": {"endpoints": {"leaf1": {"Ethernet0": "eth1"}}}},
        }
    )
    spec = _spec({"node": "leaf1", "interface": "Ethernet0"}, {"rate": "1gbit"})
    assert clab_rate_definition.validate(spec, topo) == []
    cap = _factory(spec, SimpleNamespace(topology=topo))
    assert (cap.container_id, cap.interface, cap.rate) == ("c1", "eth1", "1gbit")
