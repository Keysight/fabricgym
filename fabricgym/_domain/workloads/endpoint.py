"""WorkloadEndpoint - workload-consumed view of a DeployedTopology.

Workload runners (iperf3, a chassis traffic generator) consume `list[WorkloadEndpoint]`
rather than walking `DeployedTopology` and re-deriving per-workload
fields. One endpoint per host-role DeployedNode; the runner decides how
to use each endpoint (e.g., a chassis generator takes one rank per endpoint).
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._domain.fabric.graph import NodeRole


class WorkloadEndpoint(BaseModel):
    """One workload-addressable endpoint produced by deploy.

    The flat, per-host view a workload runner reads instead of walking
    [`DeployedTopology`][fabricgym.fabric.DeployedTopology] itself: one
    endpoint per host, describing the host's first interface. Build the
    list with [`endpoints`][fabricgym.workloads.endpoints]. A runner that
    needs every NIC of a multi-rail host still reads the topology's nodes
    directly.

    Since: v1.0.0
    """

    name: str = Field(description="Host node name in the deployed topology.")
    kind: str = Field(
        description=(
            "Device kind of the host as deployed (for example ``linux``, or ``ixos`` for "
            "a traffic-generator chassis); runners use it to decide how to drive the endpoint."
        )
    )
    control_address: str = Field(
        description=(
            "Address FabricGym dials to control the host: its management address for "
            "SSH, or the chassis address for a traffic generator. Not a data-plane address."
        )
    )
    fabric_ip: str | None = Field(
        description=(
            "The host's data-plane IP address, which workload traffic is sent to; None "
            "when the topology assigned the host no fabric address."
        )
    )
    peer_ip: str | None = Field(
        description=(
            "IP address of the switch port at the far end of the host's first "
            "interface, usable as the host's gateway; None when that link is unaddressed."
        )
    )
    port_id: str = Field(
        description=(
            "Name of the host's first interface (``interfaces[0]``), e.g. ``eth1`` or a "
            "chassis port identifier."
        )
    )
    l1_speed_mode: str | None = Field(
        description=(
            "Physical-layer speed mode of the first interface, as set by the device "
            "profile, fabric spec or inventory (for example ``MODE_400GE_PAM4_212G_KP4_FEC``); "
            "the string is passed through for the runner to interpret. None when nothing set it."
        )
    )
    extras: dict[str, str] = Field(
        {},
        description=(
            "Free-form string settings for runners. ``endpoints`` always leaves it empty; "
            "it exists for callers that build endpoints themselves."
        ),
    )


def endpoints(topology: DeployedTopology) -> list[WorkloadEndpoint]:
    """One endpoint per host-role DeployedNode.

    Uses interfaces[0] for port_id / peer_ip / l1_speed_mode. Multi-rail
    hosts retain their full interfaces list on the DeployedNode; runners
    that want per-NIC participants can opt to enumerate the topology
    directly until a flatten=True mode is added.

    Args:
        topology: The deployed topology the run targets. Only nodes with
            the host role contribute; switches are skipped.

    Returns:
        One [`WorkloadEndpoint`][fabricgym.workloads.WorkloadEndpoint] per
        host, in the topology's node order.

    Raises:
        ValueError: If a host node has no interfaces.

    Since: v1.0.0
    """
    result: list[WorkloadEndpoint] = []
    for node in topology.nodes:
        if node.role != NodeRole.HOST:
            continue
        if not node.interfaces:
            raise ValueError(
                f"Host '{node.name}' has no interfaces; cannot build a WorkloadEndpoint"
            )
        iface = node.interfaces[0]
        result.append(
            WorkloadEndpoint(
                name=node.name,
                kind=node.kind,
                control_address=node.control_address,
                fabric_ip=node.fabric_ip,
                peer_ip=iface.peer_ip,
                port_id=iface.name,
                l1_speed_mode=iface.l1_speed_mode,
            )
        )
    return result
