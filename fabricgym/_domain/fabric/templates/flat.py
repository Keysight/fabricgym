from __future__ import annotations

from fabricgym._domain.fabric.graph import ExpandedGraph, GraphLink, GraphNode, NodeRole
from fabricgym._domain.fabric.templates.registry import TemplateDefinition, TemplateParam


class FlatTemplate:
    """Flat, single-tier topology template.

    Independent switches with hosts hanging off each; there are no links
    between switches, so hosts on different switches cannot reach each
    other unless something outside the fabric joins them. Switches have the
    leaf role. Registered as `flat`.

    Since: v1.0.0
    """

    def expand(self, *, switches: int, hosts_per_switch: int) -> ExpandedGraph:
        """Expand to `switch<i>` nodes, each with its own `host<i>` nodes.

        Args:
            switches: Number of switches; at least 1.
            hosts_per_switch: Hosts attached to each switch; 0 or more.

        Raises:
            ValueError: If a count is out of range.
        """
        if switches < 1:
            raise ValueError(f"switches must be >= 1, got {switches}")
        if hosts_per_switch < 0:
            raise ValueError(f"hosts_per_switch must be >= 0, got {hosts_per_switch}")
        nodes: list[GraphNode] = []
        links: list[GraphLink] = []
        host_num = 1
        for sw_i in range(1, switches + 1):
            nodes.append(GraphNode(name=f"switch{sw_i}", role=NodeRole.LEAF, tier=0))
            for h in range(hosts_per_switch):
                nodes.append(
                    GraphNode(
                        name=f"host{host_num}", role=NodeRole.HOST, tier=-1, group=f"switch{sw_i}"
                    )
                )
                links.append(
                    GraphLink(
                        src_node=f"switch{sw_i}",
                        src_port=h + 1,
                        dst_node=f"host{host_num}",
                        dst_port=1,
                    )
                )
                host_num += 1
        return ExpandedGraph(nodes=nodes, links=links)


template_definition = TemplateDefinition(
    vendor="keysight",
    name="flat",
    description="Single-tier flat switch fabric with no spine layer",
    params=[
        TemplateParam(
            name="switches", type=int, default=..., help="Number of switches", min_value=1
        ),
        TemplateParam(
            name="hosts_per_switch",
            type=int,
            default=0,
            help="Hosts connected to each switch",
            min_value=0,
        ),
    ],
    template_factory=FlatTemplate,
)
