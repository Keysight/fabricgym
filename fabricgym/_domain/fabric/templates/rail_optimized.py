from __future__ import annotations

from fabricgym._domain.fabric.graph import ExpandedGraph, GraphLink, GraphNode, NodeRole
from fabricgym._domain.fabric.templates.registry import TemplateDefinition, TemplateParam


class RailOptimizedTemplate:
    """Rail-optimized topology for GPU clusters.

    Each host has N NICs (one per rail), each connected to a different
    rail (leaf) switch.  Every host connects to every rail switch.

    Since: v1.0.0
    """

    def expand(self, *, rails: int, hosts: int) -> ExpandedGraph:
        """Expand to `rail<r>` switches and `host<h>` nodes, fully meshed.

        Host port r connects to rail r, and rail port h connects to host h.
        Hosts have no group, since none belongs to a single switch.

        Args:
            rails: Number of rail switches (NICs per host); at least 1.
            hosts: Number of hosts; at least 1.

        Raises:
            ValueError: If a count is out of range.
        """
        if rails < 1:
            raise ValueError(f"rails must be >= 1, got {rails}")
        if hosts < 1:
            raise ValueError(f"hosts must be >= 1, got {hosts}")

        nodes: list[GraphNode] = []
        links: list[GraphLink] = []

        # Rail switches
        for r in range(1, rails + 1):
            nodes.append(GraphNode(name=f"rail{r}", role=NodeRole.RAIL, tier=0))

        # Hosts (multi-homed, no group)
        for h in range(1, hosts + 1):
            nodes.append(GraphNode(name=f"host{h}", role=NodeRole.HOST, tier=-1))

        # Links: each host connects to each rail switch
        for h in range(1, hosts + 1):
            for r in range(1, rails + 1):
                links.append(
                    GraphLink(
                        src_node=f"host{h}",
                        src_port=r,  # host port r connects to rail r
                        dst_node=f"rail{r}",
                        dst_port=h,  # rail port h connects to host h
                    )
                )

        return ExpandedGraph(nodes=nodes, links=links)


template_definition = TemplateDefinition(
    vendor="keysight",
    name="rail_optimized",
    description="Rail-optimized topology for GPU clusters with multi-homed hosts",
    params=[
        TemplateParam(
            name="rails",
            type=int,
            default=...,
            help="Number of rail switches (one per GPU NIC)",
            min_value=1,
        ),
        TemplateParam(
            name="hosts",
            type=int,
            default=...,
            help="Number of hosts (each connects to every rail)",
            min_value=1,
        ),
    ],
    template_factory=RailOptimizedTemplate,
)
