"""containerlab-linux-bgp: bird eBGP convergence + cross-leaf data plane.

Test order inside this module matters for wall-time (convergence is polled
first), but every test polls independently so `-k` selection stays correct.
"""

from __future__ import annotations

import ipaddress
import json

import pytest

from fabricgym._domain.fabric.graph import NodeRole

from .harness import docker_exec, hosts_by_leaf, ping_check, poll_until, roles_by_name

pytestmark = pytest.mark.clab

ROUTER_ROLES = (NodeRole.SPINE, NodeRole.LEAF)


def _routers(lab):
    return [n for n in lab.deployed.nodes if n.role in ROUTER_ROLES]


def test_bgp_sessions_established(linux_bgp_lab):
    lab = linux_bgp_lab
    roles = roles_by_name(lab.deployed)

    def check():
        details = []
        all_ok = True
        for node in _routers(lab):
            expected = sum(1 for i in node.interfaces if roles[i.peer] in ROUTER_ROLES)
            r = docker_exec(lab.container(node.name), "birdc", "show", "protocols")
            if r.returncode != 0:
                all_ok = False
                details.append(f"{node.name}: birdc failed: {r.stderr.strip()}")
                continue
            bgp_lines = [ln for ln in r.stdout.splitlines() if " BGP " in ln]
            established = [ln for ln in bgp_lines if "Established" in ln]
            if len(established) != expected:
                all_ok = False
            details.append(
                f"{node.name}: {len(established)}/{expected} Established\n" + "\n".join(bgp_lines)
            )
        return all_ok, "\n".join(details)

    poll_until(check, timeout=180, describe="all bird BGP sessions Established")


def test_leaf_learns_remote_host_routes(linux_bgp_lab):
    lab = linux_bgp_lab
    roles = roles_by_name(lab.deployed)
    leaves = sorted(
        (n for n in lab.deployed.nodes if n.role == NodeRole.LEAF), key=lambda n: n.name
    )
    assert len(leaves) >= 2, "scenario needs two leaves"
    local, remote = leaves[0], leaves[1]
    remote_nets = {
        str(ipaddress.ip_interface(f"{i.ip}/{i.prefix_len}").network)
        for i in remote.interfaces
        if roles[i.peer] == NodeRole.HOST and i.ip
    }
    assert remote_nets, f"{remote.name} has no host-facing networks in the plan"

    def check():
        r = docker_exec(lab.container(local.name), "ip", "-j", "route")
        if r.returncode != 0:
            return False, f"ip -j route failed: {r.stderr}"
        dsts = {e.get("dst") for e in json.loads(r.stdout)}
        missing = remote_nets - dsts
        return not missing, f"missing on {local.name}: {sorted(missing)}"

    poll_until(
        check, timeout=120, describe=f"{local.name} kernel routes to {remote.name} host nets"
    )


def test_cross_leaf_host_ping_over_fabric(linux_bgp_lab):
    lab = linux_bgp_lab
    groups = hosts_by_leaf(lab.deployed)
    assert len(groups) >= 2, "scenario needs hosts on two leaves"
    (_, hosts_a), (_, hosts_b) = sorted(groups.items())[:2]
    src = sorted(hosts_a, key=lambda n: n.name)[0]
    dst = sorted(hosts_b, key=lambda n: n.name)[0]
    target = dst.interfaces[0].ip
    poll_until(
        lambda: ping_check(lab.container(src.name), target),
        timeout=120,
        describe=f"{src.name} -> {dst.name} ({target}) cross-leaf ping",
    )
