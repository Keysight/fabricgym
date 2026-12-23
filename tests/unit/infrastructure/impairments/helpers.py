"""Shared helpers for the GPU impairment tests."""

from __future__ import annotations

from fabricgym._domain.fabric.deployed import DeployedNode, DeployedTopology, ExecutorConfig
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.impairments.spec import ImpairmentSpec
from tests.unit.application.helpers import minimal_deployed


def ssh_topology() -> DeployedTopology:
    """Hosts h1, h2 with SSH executors (the trials helper's topology, nodes overridden)."""
    nodes = [
        DeployedNode(
            name=h,
            role=NodeRole.LEAF,
            tier=0,
            profile="adhoc",
            kind="linux",
            nos_version="unknown",
            control_address=h,
            interfaces=[],
            executor=ExecutorConfig(type="ssh", host=h, interface="eth1"),  # type: ignore[call-arg]
        )
        for h in ("h1", "h2")
    ]
    return minimal_deployed("gpu-unit").model_copy(update={"nodes": nodes})


def gpu_decl(params, hold=None, *, kind="gpu-power-cap", target=None):
    trig = {"anchor": {"kind": "run_start"}, "tolerance": 30.0, **({"hold": hold} if hold else {})}
    return ImpairmentSpec(
        name="cap", kind=kind, target=target or {"hosts": ["h1"]}, params=params, trigger=trig
    )
