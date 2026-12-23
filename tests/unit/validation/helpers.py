"""Shared helpers for the topology lint tests."""

from __future__ import annotations

from pathlib import Path

import yaml


def write_containerlab_platform(root: Path) -> Path:
    """Platform fixture mirroring fabric/platforms/containerlab.yaml."""
    data = {
        "name": "containerlab",
        "addressing": {
            "source": "allocate",
            "fabric_base": "10.0.0.0/16",
            "host_base": "10.1.0.0/16",
        },
        "role_defaults": {
            "spine": {"nos": "linux"},
            "leaf": {"nos": "linux"},
            "host": {"nos": "linux"},
        },
        "kind_mappings": {"linux": {"config_method": "ssh", "telemetry": "none"}},
    }
    p = root / "platforms" / "containerlab.yaml"
    p.write_text(yaml.dump(data))
    return p


def make_minimal_bound(
    bound_path: Path,
    *,
    platform: str = "containerlab",
    binding: str | None = None,
    credentials: str | None = None,
    full_l3: bool = True,
) -> None:
    """Construct a minimal 2-node p2p bound and save to disk.

    full_l3=False leaves IPs null (allocate-platform corner case).
    """
    from fabricgym._domain.fabric.bound import (
        BoundInterface,
        BoundLink,
        BoundNode,
        BoundTopology,
    )
    from fabricgym._domain.fabric.graph import NodeRole

    def _iface(name: str, peer: str, peer_port: str, ip: str | None) -> BoundInterface:
        return BoundInterface(
            name=name,
            port_index=1,
            peer=peer,
            peer_port=peer_port,
            ip=ip if full_l3 else None,
            prefix_len=31 if full_l3 else None,
        )

    def _node(name: str, peer: str, ip: str | None) -> BoundNode:
        return BoundNode(
            name=name,
            role=NodeRole.HOST,
            tier=0,
            profile="netshoot-host",
            kind="linux",
            nos_version="latest",
            interfaces=[_iface("eth1", peer, "eth1", ip)],
        )

    bound = BoundTopology(
        name="p2p",
        template="pointtopoint",
        params={"hosts": 2},
        platform=platform,
        binding=binding,
        credentials=credentials,
        nodes=[_node("host1", "host2", "10.0.0.0"), _node("host2", "host1", "10.0.0.1")],
        links=[BoundLink(src_node="host1", src_port="eth1", dst_node="host2", dst_port="eth1")],
    )
    bound.save_yaml(bound_path)
