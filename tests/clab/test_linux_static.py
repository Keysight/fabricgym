"""containerlab-linux-static: deploy lifecycle + addressing + same-leaf data plane.

No routing is configured in this scenario (`netshoot-router`, routing: none),
so cross-leaf reachability is intentionally NOT asserted — that is the BGP
scenario's job.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from .harness import docker_exec, hosts_by_leaf, ping_check, poll_until

pytestmark = pytest.mark.clab


def test_all_containers_running(linux_static_lab):
    lab = linux_static_lab
    for node in lab.deployed.nodes:
        container = lab.container(node.name)
        assert node.executor.container_id == container
        r = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Status}}", container],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert r.returncode == 0, f"{container}: docker inspect failed: {r.stderr}"
        assert r.stdout.strip() == "running", f"{container} state: {r.stdout.strip()}"


def test_fabric_interfaces_carry_planned_ips(linux_static_lab):
    lab = linux_static_lab
    for node in lab.deployed.nodes:
        r = docker_exec(lab.container(node.name), "ip", "-j", "addr")
        assert r.returncode == 0, f"{node.name}: ip -j addr failed: {r.stderr}"
        actual = {
            (ifc["ifname"], a["local"], a["prefixlen"])
            for ifc in json.loads(r.stdout)
            for a in ifc.get("addr_info", [])
            if a.get("family") == "inet"
        }
        for ifc in node.interfaces:
            if not ifc.ip:
                continue
            assert (ifc.name, ifc.ip, ifc.prefix_len) in actual, (
                f"{node.name}: expected {ifc.ip}/{ifc.prefix_len} on {ifc.name}; "
                f"container has {sorted(actual)}"
            )


def test_same_leaf_host_ping_over_fabric(linux_static_lab):
    lab = linux_static_lab
    groups = hosts_by_leaf(lab.deployed)
    leaf, hosts = next((k, v) for k, v in sorted(groups.items()) if len(v) >= 2)
    src, dst = sorted(hosts, key=lambda n: n.name)[:2]
    target = dst.interfaces[0].ip
    poll_until(
        lambda: ping_check(lab.container(src.name), target),
        timeout=60,
        describe=f"{src.name} -> {dst.name} ({target}) same-leaf ping via {leaf}",
    )
