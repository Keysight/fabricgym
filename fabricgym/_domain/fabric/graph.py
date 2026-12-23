from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, model_validator


class NodeRole(str, Enum):
    """Role of a node in the topology graph: super_spine, spine, leaf, rail, or host.

    Since: v1.0.0
    """

    SUPER_SPINE = "super_spine"
    """Top-tier switch of a 3-tier Clos, meshed to every spine."""
    SPINE = "spine"
    """Switch meshed to every leaf (and to every super-spine when there are any)."""
    LEAF = "leaf"
    """Switch hosts attach to; also every switch of a flat fabric."""
    RAIL = "rail"
    """Rail switch of a rail-optimized fabric; every host has one NIC on each rail."""
    HOST = "host"
    """Workload endpoint: a server, or a traffic-generator chassis port."""


class GraphNode(BaseModel):
    """One switch or host of an expanded fabric shape.

    A template names its nodes and says what each one is; binding later gives
    each node a device profile chosen by its role, and deploying gives it an
    address and an executor.

    Since: v1.0.0
    """

    name: str
    """Node name, unique in the graph; links and the bound topology use it."""
    role: NodeRole
    """What the node is; the role binding picks its device profile by role."""
    tier: int
    """Height in the fabric: hosts -1, leaf (or rail, or flat) switches 0,
    spines 1, super-spines 2. Both hosts of a point-to-point pair are 0."""
    group: str | None = None
    """For a host, the switch it hangs off (e.g. its leaf); hosts sharing a
    group are treated as one rack. None when the shape has no such switch."""


class GraphLink(BaseModel):
    """One cable between two nodes of an expanded graph.

    Ports are 1-based indexes on each node; the platform maps them to
    interface names (on containerlab, port 1 is ``eth1``).

    Since: v1.0.0
    """

    src_node: str
    """Name of the node at one end."""
    src_port: int
    """1-based port index on `src_node`."""
    dst_node: str
    """Name of the node at the other end."""
    dst_port: int
    """1-based port index on `dst_node`."""


class ExpandedGraph(BaseModel):
    """What a topology template's `expand()` returns: the fabric's nodes and links.

    Everything after the template (binding, addressing, deploying) works from
    this graph. It checks itself when built: node names are unique and every
    link joins two nodes it holds.

    Raises:
        ValueError: Two nodes share a name, or a link names a node that is
            not in `nodes` (pydantic reports it as a ``ValidationError``).

    Since: v1.0.0
    """

    nodes: list[GraphNode]
    """Every switch and host, in the order the bound topology lists them."""
    links: list[GraphLink]
    """Every cable between them."""

    @model_validator(mode="after")
    def _validate_graph(self) -> ExpandedGraph:
        names = [n.name for n in self.nodes]
        if len(names) != len(set(names)):
            dupes = [n for n in names if names.count(n) > 1]
            raise ValueError(f"Duplicate node name: {dupes[0]}")
        name_set = set(names)
        for link in self.links:
            if link.src_node not in name_set:
                raise ValueError(f"Link references unknown node: {link.src_node}")
            if link.dst_node not in name_set:
                raise ValueError(f"Link references unknown node: {link.dst_node}")
        return self

    def nodes_by_role(self, role: NodeRole) -> list[GraphNode]:
        """The nodes with `role`, in graph order."""
        return [n for n in self.nodes if n.role == role]
