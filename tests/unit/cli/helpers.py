"""Shared helpers for the CLI tests: lab trees, deployed artifacts, run arguments."""

from __future__ import annotations

from pathlib import Path

import yaml
from rich.console import Console

from fabricgym._domain.fabric.deployed import (
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole

REPO_FABRIC = Path(__file__).resolve().parents[3] / "fabric"


def lab_with_spec(root: Path, name: str = "lab-p2p") -> Path:
    """A lab whose spec has a name distinct from the shipped example (labels stay unique)."""
    specs = root / "fabric" / "specs"
    specs.mkdir(parents=True)
    text = (REPO_FABRIC / "examples" / "p2p-linux.yaml").read_text()
    (specs / f"{name}.yaml").write_text(text.replace("fabric: p2p-linux", f"fabric: {name}"))
    return root / "fabric"


def write_deployed(tmp_path: Path, *, credentials: str | None, cred_ref: str | None) -> Path:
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
                {"type": "ssh", "host": f"h{i}", "interface": "eth1", "credential_ref": cred_ref}
            ),
            telemetry=[],
        )
        for i in (1, 2)
    ]
    topo = DeployedTopology(
        name="t",
        state=DeploymentState.DEPLOYED,
        platform="physical",
        nodes=nodes,
        links=[],
        credentials=credentials,
    )
    out = tmp_path / "deployed.yaml"
    out.write_text(yaml.dump(topo.model_dump(mode="json")))
    return out


def common_run_args(topology: Path, **overrides):
    base = {
        "console": Console(),
        "topology": topology,
        "workload": "traffic",
        "message_sizes": "1024",
        "repetitions": 1,
        "tags": "",
        "fresh_telemetry": False,
        "cicd": True,  # avoid first-time setup branches
        "generate_report": False,
        "adaptive_sampling": False,
        "cv_threshold": 10.0,
        "max_repetitions": 5,
        "output_dir": None,
        "save_process_logs": False,
        "quiet": True,
        "verbose": False,
    }
    base.update(overrides)
    return base


def write_minimal_bound(path: Path, *, with_l3=True):
    content = """\
file_kind: bound_topology
name: t
template: clos
params: {}
platform: physical
credentials: physical-lab
nodes:
- name: spine1
  role: spine
  tier: 1
  profile: sonic-spine-frr
  kind: sonic
  nos_version: '202012'
  interfaces:
  - {name: Eth0, port_index: 1, peer: leaf1, peer_port: Eth0, ip: 10.0.0.0, prefix_len: 31}
  bgp_asn: 65001
  router_id: 10.0.0.1
  host: spine-a
  credential_ref: sonic-admin
links:
- {src_node: spine1, src_port: Eth0, dst_node: leaf1, dst_port: Eth0}
"""
    if not with_l3:
        content = content.replace(", ip: 10.0.0.0, prefix_len: 31", "")
        content = content.replace("  bgp_asn: 65001\n  router_id: 10.0.0.1\n", "")
    path.write_text(content)


def write_credentials(path: Path):
    path.write_text(
        "file_kind: credentials\ncredentials:\n  sonic-admin: {method: password, username: a, password: b}\n"
    )
