"""What the containerlab interface kinds share: target checks, endpoint names, docker exec."""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from fabricgym._domain.fabric.deployed import DeployedTopology
    from fabricgym._domain.impairments.spec import ImpairmentSpec


def docker_runner(container_id: str) -> Callable[[str], str]:
    from fabricgym._infrastructure.workloads.executor import DockerExecutor

    executor = DockerExecutor(container_id=container_id)
    return lambda cmd: executor.execute(cmd).stdout.strip()


def validate_target(kind: str, spec: "ImpairmentSpec", topology: "DeployedTopology") -> list[str]:
    """A `{node, interface}` target: a containerlab node and one of its fabric links."""
    target = spec.target
    missing = [k for k in ("node", "interface") if k not in target]
    if missing:
        return [f"{kind} target needs {', '.join(missing)}"]
    node = next((n for n in topology.nodes if n.name == target["node"]), None)
    if node is None:
        return [f"node '{target['node']}' is not in topology '{topology.name}'"]
    errors: list[str] = []
    if topology.platform != "containerlab" or node.executor.type != "docker":
        errors.append(f"node '{node.name}' is not a containerlab node")
    if target["interface"] not in {i.name for i in node.interfaces}:
        errors.append(f"'{target['interface']}' is not a fabric link on '{node.name}'")
    return errors


def endpoint(spec: "ImpairmentSpec", topology: "DeployedTopology") -> tuple[str, str]:
    """The target's container id and its container-side interface name.

    A port wired under another name (docker-sonic-vs: Ethernet0 is eth1) is
    acted on through its container-side link endpoint, which the deployer records.
    """
    node = next(n for n in topology.nodes if n.name == spec.target["node"])
    container_id = (node.executor.model_extra or {})["container_id"]
    endpoints = topology.platform_stash.get("containerlab", {}).get("endpoints", {})
    interface = spec.target["interface"]
    return container_id, endpoints.get(node.name, {}).get(interface, interface)
