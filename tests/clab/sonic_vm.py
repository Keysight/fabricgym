"""Switch-side helpers for the sonic-vm scenario: SSH, LLDP, BGP, gNMI.

The VMs are reached over SSH with the login the containerlab platform file
gives the `sonic-vm` kind, read from that file so the suite and the deployer
can never disagree on it.
"""

from __future__ import annotations

import json
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from pathlib import Path
from typing import Callable

import paramiko
import pytest
import yaml

from fabricgym._application.fabric_resolver import load_platform_mapping
from fabricgym._domain.fabric.credentials import PasswordCredential
from fabricgym._domain.fabric.deployed import DeployedNode
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.platform import ContainerlabSsh
from fabricgym._infrastructure.fabric.managed_ssh import ManagedSSHExecutor, SSHConnectFailure
from fabricgym._infrastructure.telemetry.gnmic import GNMIC_IMAGE
from fabricgym.telemetry import build_gnmic_config

from .harness import REPO, DeployedLab, bgp_peer_states, poll_until

SWITCH_ROLES = (NodeRole.SPINE, NodeRole.LEAF)


@cache
def vm_access() -> ContainerlabSsh:
    """The `sonic-vm` kind's SSH block from the shipped containerlab platform."""
    mapping = load_platform_mapping("containerlab", [REPO / "fabric"])
    access = mapping.kind_mappings["sonic-vm"].ssh
    assert access is not None, "containerlab platform has no ssh block for sonic-vm"
    return access


def switches(lab: DeployedLab) -> list[DeployedNode]:
    """The lab's spine and leaf nodes, in name order."""
    return sorted((n for n in lab.deployed.nodes if n.role in SWITCH_ROLES), key=lambda n: n.name)


def vm_executor(node: DeployedNode) -> ManagedSSHExecutor:
    access = vm_access()
    assert node.control_address, f"{node.name} has no management address in the deployed file"
    return ManagedSSHExecutor(
        host=node.control_address,
        credential=PasswordCredential(username=access.username, password=access.password),
    )


def try_run(node: DeployedNode, command: str, timeout: int = 60) -> subprocess.CompletedProcess:
    """Run *command* on the VM; the caller decides what a failure means."""
    executor = vm_executor(node)
    try:
        return executor.execute_single(command, timeout=timeout)
    finally:
        executor.close()


def run(node: DeployedNode, command: str, timeout: int = 60) -> str:
    """Run *command* on the VM and return stdout; fail the test on a non-zero exit."""
    r = try_run(node, command, timeout=timeout)
    if r.returncode != 0:
        pytest.fail(
            f"{node.name}: `{command}` exited {r.returncode}\n"
            f"--- stdout ---\n{r.stdout}\n--- stderr ---\n{r.stderr}"
        )
    return str(r.stdout)


def lldp_neighbors(node: DeployedNode) -> dict[str, str]:
    """Local interface -> neighbor system name, from `show lldp table`."""
    seen: dict[str, str] = {}
    for line in run(node, "show lldp table").splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0].startswith("Ethernet"):
            seen[fields[0]] = fields[1]
    return seen


def bgp_summary(node: DeployedNode) -> dict:
    """`show bgp summary json`'s ipv4Unicast block ({} while BGP is unconfigured)."""
    out = run(node, "vtysh -c 'show bgp summary json'")
    return dict(json.loads(out or "{}").get("ipv4Unicast", {}))


def not_ready_on_error(
    check: Callable[[], tuple[bool, str]],
) -> Callable[[], tuple[bool, str]]:
    """Wrap a poll check so a failing command or an unreachable VM reads as
    "not ready yet" instead of ending the poll.

    `run` fails the test on a non-zero exit, which inside `poll_until` would
    end the poll at once: wrong while a service the poll waits for (lldp after
    a `config reload`, bgpd after a routing push) is still restarting.
    """

    def wrapped() -> tuple[bool, str]:
        try:
            return check()
        except (pytest.fail.Exception, SSHConnectFailure, OSError, paramiko.SSHException) as exc:
            return False, f"not ready: {exc}"

    return wrapped


def bgp_converged(states: dict[str, str], expected: int) -> bool:
    """Exactly *expected* peers, every one Established."""
    return len(states) == expected and all(s == "Established" for s in states.values())


def fabric_peer_count(lab: DeployedLab, node: DeployedNode) -> int:
    """How many spine–leaf neighbors *node* has in the lab's deployed topology."""
    roles = {n.name: n.role for n in lab.deployed.nodes}
    return sum(1 for i in node.interfaces if roles[i.peer] in SWITCH_ROLES)


def wait_bgp_established(lab: DeployedLab, nodes: list[DeployedNode], timeout: int = 180) -> None:
    """Poll until every node has one Established session per spine–leaf neighbor."""

    def check() -> tuple[bool, str]:
        all_ok, details = True, []
        for node in nodes:
            states = bgp_peer_states(run(node, "vtysh -c 'show bgp summary json'"))
            expected = fabric_peer_count(lab, node)
            all_ok &= bgp_converged(states, expected)
            details.append(f"{node.name}: want {expected} Established, got {states}")
        return all_ok, "\n".join(details)

    poll_until(
        not_ready_on_error(check),
        timeout=timeout,
        describe="every switch's BGP sessions Established",
    )


def _stdout_config(lab: DeployedLab) -> dict:
    """FabricGym's own collector config for the lab, its output replaced by stdout.

    `build_gnmic_config` resolves each SONiC port's counter OID over gNMI:
    the step most likely to break, so the suite goes through it.
    """
    gnmi_nodes = [n for n in lab.deployed.nodes if "gnmi" in (n.telemetry or [])]
    config = build_gnmic_config(gnmi_nodes).model_dump()
    config["outputs"] = {"stdout": {"type": "file", "file-type": "stdout", "format": "event"}}
    for subscription in config.get("subscriptions", {}).values():
        if "outputs" in subscription:
            subscription["outputs"] = ["stdout"]
    return config


def _events(text: str) -> list[dict]:
    """The event dicts in gnmic's stdout: concatenated JSON arrays and objects."""
    decoder, i = json.JSONDecoder(), 0
    events: list[dict] = []
    while True:
        starts = [p for p in (text.find("[", i), text.find("{", i)) if p >= 0]
        if not starts:
            return events
        try:
            obj, i = decoder.raw_decode(text, min(starts))
        except json.JSONDecodeError:
            i = min(starts) + 1
            continue
        events.extend(e for e in (obj if isinstance(obj, list) else [obj]) if isinstance(e, dict))


def gnmi_counter_sources(lab: DeployedLab, window_s: int = 60) -> dict[str, int]:
    """Switch name -> number of COUNTERS_DB events gnmic received in *window_s*.

    Runs FabricGym's collector config in a gnmic container on the host network
    (as `GnmicAdapter` runs it), named for this call and removed by that name.
    """
    workdir = Path(lab.sandbox) / "gnmic" / uuid.uuid4().hex[:8]
    workdir.mkdir(parents=True)
    (workdir / "gnmic.yaml").write_text(yaml.safe_dump(_stdout_config(lab)))
    name = f"fgtest-gnmic-{workdir.name}"
    try:
        subprocess.run(
            ["docker", "run", "-d", "--name", name, "--network", "host"]
            + ["-v", f"{workdir}:/cfg", GNMIC_IMAGE, "--config", "/cfg/gnmic.yaml", "subscribe"],
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )
        time.sleep(window_s)  # the sample window itself, not a readiness wait
        logs = subprocess.run(
            ["docker", "logs", name], capture_output=True, text=True, timeout=60
        ).stdout
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, text=True, timeout=60)
    counts: dict[str, int] = {}
    for event in _events(logs):
        values = event.get("values", {})
        if any(str(k).startswith("/COUNTERS/oid:") for k in values):
            source = str(event.get("tags", {}).get("source", ""))
            counts[source] = counts.get(source, 0) + 1
    return counts


def interface_addresses(node: DeployedNode) -> dict[str, str]:
    """Ethernet interface -> "ip/prefix", from `show ip interfaces`."""
    found: dict[str, str] = {}
    for line in run(node, "show ip interfaces").splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0].startswith("Ethernet") and "/" in fields[1]:
            found[fields[0]] = fields[1]
    return found


def port_mtu(node: DeployedNode, port: str) -> str:
    return run(node, f"sonic-cfggen -d -v 'PORT[\"{port}\"].mtu'").strip()


def reset_to_bare(lab: DeployedLab) -> None:
    """Rerun the `sonic-vm` prepare commands on every switch, in parallel.

    They are the containerlab deployer's own (strip the factory/clab L3 and BGP
    tables, `config reload`, wait for swss and bgp), read from the platform
    file and `sudo`-prefixed as `_configure_ssh_nodes` does, so the reset
    stays in step with what deploy does. About 35 s on a 48-core KVM host.
    """
    access = vm_access()
    commands = [
        c if not access.sudo or c.startswith("sudo ") else f"sudo {c}"
        for c in access.prepare_commands
    ]

    def reset(node: DeployedNode) -> None:
        for command in commands:
            run(node, command, timeout=access.ready_timeout_s)

    with ThreadPoolExecutor(max_workers=8) as pool:
        for future in [pool.submit(reset, n) for n in switches(lab)]:
            future.result()
