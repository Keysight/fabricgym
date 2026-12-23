"""containerlab-sonic-frr: docker-sonic-vs switches, FRR eBGP, dataplane.

docker-sonic-vs is the containerlab SONiC model for throughput; it runs no
gNMI server and no lldpd, so neither is checked here
(tests/clab/README.md). `show` needs sudo, which
the image lacks: the checks use vtysh directly.
"""

from __future__ import annotations

import pytest

from fabricgym._domain.fabric.graph import NodeRole

from .harness import (
    bgp_peer_states,
    docker_exec,
    hosts_by_leaf,
    ping_check,
    poll_until,
    roles_by_name,
)

pytestmark = [pytest.mark.clab, pytest.mark.clab_sonic]

ROUTER_ROLES = (NodeRole.SPINE, NodeRole.LEAF)
# Measured: 1.7 and 3.8 Gbit/s host to host. The floor catches a
# dataplane that forwards only at control-plane rates (sonic-vm's few Mbit/s).
BANDWIDTH_FLOOR_GBPS = 0.5


def test_bgp_sessions_established(sonic_vs_lab):
    lab = sonic_vs_lab
    roles = roles_by_name(lab.deployed)
    routers = [n for n in lab.deployed.nodes if n.role in ROUTER_ROLES]

    def check():
        all_ok, details = True, []
        for node in routers:
            expected = sum(1 for i in node.interfaces if roles[i.peer] in ROUTER_ROLES)
            r = docker_exec(lab.container(node.name), "vtysh", "-c", "show bgp summary json")
            if r.returncode != 0:
                all_ok = False
                details.append(f"{node.name}: vtysh failed: {r.stderr.strip()}")
                continue
            states = bgp_peer_states(r.stdout)
            established = [p for p, s in states.items() if s == "Established"]
            if len(established) != expected or len(states) != expected:
                all_ok = False
            details.append(f"{node.name}: {len(established)}/{expected} Established {states}")
        return all_ok, "\n".join(details)

    poll_until(check, timeout=180, describe="every switch's FRR sessions Established")


def test_cross_leaf_host_ping_over_fabric(sonic_vs_lab):
    lab = sonic_vs_lab
    groups = hosts_by_leaf(lab.deployed)
    assert len(groups) >= 2, "scenario needs hosts on two leaves"
    (_, hosts_a), (_, hosts_b) = sorted(groups.items())[:2]
    src = sorted(hosts_a, key=lambda n: n.name)[0]
    dst = sorted(hosts_b, key=lambda n: n.name)[0]
    target = dst.interfaces[0].ip
    assert target, f"{dst.name} has no fabric address"
    poll_until(
        lambda: ping_check(lab.container(src.name), target),
        timeout=180,
        describe=f"{src.name} -> {dst.name} ({target}) cross-leaf ping",
    )


def test_measured_bandwidth_above_floor(sonic_vs_lab):
    measured = sonic_vs_lab.deployed.measured_bandwidth_gbps
    assert measured is not None, "deploy recorded no bandwidth measurement"
    assert measured >= BANDWIDTH_FLOOR_GBPS, (
        f"deploy measured {measured} Gbit/s host to host, below the "
        f"{BANDWIDTH_FLOOR_GBPS} Gbit/s floor for docker-sonic-vs"
    )
