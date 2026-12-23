from unittest.mock import MagicMock, patch

import pytest

from fabricgym._application.rank_builder import create_ranks
from fabricgym._domain.fabric.deployed import (
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole


class TestCreateRanks:
    @patch("fabricgym._application.rank_builder.create_executor")
    def test_create_ranks_from_deployed(self, mock_create):
        mock_create.return_value = MagicMock()
        nodes = [
            DeployedNode(
                name="host1",
                role=NodeRole.HOST,
                tier=-1,
                group="leaf1",
                profile="lk",
                kind="linux",
                nos_version="1",
                fabric_ip="10.1.1.2",
                control_address="172.20.0.5",
                interfaces=[],
                executor=ExecutorConfig.model_validate({"type": "docker", "container_id": "c1"}),
            ),
            DeployedNode(
                name="host2",
                role=NodeRole.HOST,
                tier=-1,
                group="leaf2",
                profile="lk",
                kind="linux",
                nos_version="1",
                fabric_ip="10.1.2.2",
                control_address="172.20.0.6",
                interfaces=[],
                executor=ExecutorConfig.model_validate({"type": "docker", "container_id": "c2"}),
            ),
            DeployedNode(
                name="spine1",
                role=NodeRole.SPINE,
                tier=1,
                profile="s",
                kind="sonic",
                nos_version="1",
                fabric_ip="10.0.0.1",
                control_address="172.20.0.2",
                interfaces=[],
                executor=ExecutorConfig.model_validate({"type": "docker", "container_id": "c0"}),
            ),
        ]
        topo = DeployedTopology(
            name="test",
            state=DeploymentState.DEPLOYED,
            platform="containerlab",
            nodes=nodes,
            links=[],
            platform_stash={},
        )
        ranks = create_ranks(topo)
        assert len(ranks) == 2
        assert ranks[0].name == "host1"
        assert ranks[0].ip == "10.1.1.2"
        assert ranks[0].rank_id == 0
        assert ranks[1].rank_id == 1
        assert mock_create.call_count == 2


class TestCreateRanksCredentialStore:
    @patch("fabricgym._application.rank_builder.create_executor")
    def test_threads_credential_store(self, mock_create):
        from fabricgym._domain.fabric.credentials import CredentialStore, SSHAgentCredential

        store = CredentialStore({"agent": SSHAgentCredential(username="agent-user")})
        nodes = [
            DeployedNode(
                name=f"host{i}",
                role=NodeRole.HOST,
                tier=-1,
                profile="l",
                kind="linux",
                nos_version="1",
                fabric_ip=f"10.0.0.{i}",
                control_address=f"10.0.1.{i}",
                interfaces=[],
                executor=ExecutorConfig.model_validate(
                    {"type": "ssh", "host": f"h{i}", "interface": "eth1", "credential_ref": "agent"}
                ),
            )
            for i in (1, 2)
        ]
        topo = DeployedTopology(
            name="t",
            state=DeploymentState.DEPLOYED,
            platform="physical",
            nodes=nodes,
            links=[],
        )
        create_ranks(topo, credential_store=store)
        for call in mock_create.call_args_list:
            assert call.kwargs.get("credential_store") is store


class TestCreateRanksUnmanagedL3:
    def test_unaddressed_host_raises_naming_the_host(self):
        node = DeployedNode(
            name="unaddressed-host",
            role=NodeRole.HOST,
            tier=-1,
            profile="l",
            kind="linux",
            nos_version="1",
            fabric_ip=None,
            control_address="192.0.2.10",
            interfaces=[],
            executor=ExecutorConfig.model_validate({"type": "docker", "container_id": "c1"}),
        )
        topo = DeployedTopology(
            name="t",
            state=DeploymentState.DEPLOYED,
            platform="physical",
            nodes=[node],
            links=[],
        )
        with pytest.raises(ValueError, match="unaddressed-host"):
            create_ranks(topo)


def test_create_ranks_refuses_a_host_without_a_fabric_interface():
    node = DeployedNode(
        name="gpu01",
        role=NodeRole.HOST,
        tier=-1,
        profile="h",
        kind="linux",
        nos_version="1",
        control_address="192.0.2.21",
        interfaces=[],
        executor=ExecutorConfig.model_validate({"type": "ssh", "host": "192.0.2.21"}),
    )
    topo = DeployedTopology(
        name="rack", state=DeploymentState.DEPLOYED, platform="physical-l2", nodes=[node], links=[]
    )
    with pytest.raises(ValueError, match="gpu01.*hosts-only fabric"):
        create_ranks(topo)


def test_no_fabric_interface_refusal_is_true_for_the_builtin_localhost_too():
    """The same refusal covers a hosts-only fabric and the built-in localhost, so it
    must not claim the host is in a fabric with no links."""
    node = DeployedNode(
        name="gpu01",
        role=NodeRole.HOST,
        tier=-1,
        profile="h",
        kind="linux",
        nos_version="1",
        control_address="192.0.2.21",
        interfaces=[],
        executor=ExecutorConfig.model_validate({"type": "ssh", "host": "192.0.2.21"}),
    )
    topo = DeployedTopology(
        name="rack", state=DeploymentState.DEPLOYED, platform="physical-l2", nodes=[node], links=[]
    )
    with pytest.raises(ValueError) as exc_info:
        create_ranks(topo)
    message = str(exc_info.value)
    assert "host 'gpu01' has no fabric interface" in message
    assert "hosts-only fabric" in message and "built-in localhost" in message
    assert "no links" not in message
    assert "management interface is never used" in message
