import pytest

from fabricgym._domain.fabric.builtin import LOCALHOST, localhost_topology
from fabricgym._domain.fabric.deployed import DeploymentState
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.fabric.executor_factory import create_executor
from fabricgym._infrastructure.workloads.executor import LocalExecutor

pytestmark = pytest.mark.unit


def test_localhost_topology_shape():
    t = localhost_topology()
    assert (t.name, t.state, t.platform, t.links) == (
        LOCALHOST,
        DeploymentState.DEPLOYED,
        "physical-l2",
        [],
    )
    [node] = t.nodes
    assert (
        node.role == NodeRole.HOST and node.control_address == "127.0.0.1" and node.interfaces == []
    )
    assert t.credentials is None and node.executor.credential_ref is None
    ex = create_executor(node.executor)
    assert isinstance(ex, LocalExecutor) and ex.interface is None
