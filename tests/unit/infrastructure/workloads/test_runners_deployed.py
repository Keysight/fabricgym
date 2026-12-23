"""The workload runners against a DeployedTopology: credentials and hosts-only refusals."""

import importlib
from unittest.mock import patch

import pytest

from fabricgym._domain.fabric.credentials import CredentialStore, SSHAgentCredential
from fabricgym._domain.fabric.deployed import (
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole


def _topo_with_credref():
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
    return DeployedTopology(
        name="t",
        state=DeploymentState.DEPLOYED,
        platform="physical",
        nodes=nodes,
        links=[],
    )


class _Stop(Exception):
    pass


def _definition(name: str):
    return importlib.import_module(
        f"fabricgym._infrastructure.workloads.{name}"
    ).workload_definition


def test_traffic_runner_threads_credential_store_into_create_ranks():
    name = "traffic"
    from fabricgym._domain.workload import Workload
    from fabricgym._domain.workloads.runtime import RuntimeContext
    from fabricgym._infrastructure.workloads import traffic as mod

    store = CredentialStore({"agent": SSHAgentCredential(username="agent-user")})
    runner = _definition(name).runner_factory(RuntimeContext(credential_store=store))
    with patch.object(mod, "create_ranks", side_effect=_Stop) as mock_cr:
        with pytest.raises(_Stop):
            runner.run(Workload(kind=name, message_sizes_mb=[256]), _topo_with_credref())
    assert mock_cr.call_args.kwargs.get("credential_store") is store


def _link_less_topology() -> DeployedTopology:
    """A hosts-only fabric: one host, no links, no fabric IP, bandwidth never measured."""
    return DeployedTopology(
        name="rack",
        state=DeploymentState.DEPLOYED,
        platform="physical-l2",
        measured_bandwidth_gbps=None,
        nodes=[
            DeployedNode(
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
        ],
        links=[],
    )


def test_unpatched_runner_refuses_a_hosts_only_fabric_by_name():
    """On a hosts-only fabric the bandwidth is never measured; the user must still get
    the refusal naming the host, not a complaint about bandwidth or the pattern."""
    from fabricgym._domain.workload import Workload
    from fabricgym._domain.workloads.runtime import RuntimeContext

    name = "traffic"
    runner = _definition(name).runner_factory(RuntimeContext())
    workload = Workload(kind=name, message_sizes_mb=[256])
    with pytest.raises(ValueError, match="gpu01.*hosts-only fabric"):
        runner.run(workload, _link_less_topology())
