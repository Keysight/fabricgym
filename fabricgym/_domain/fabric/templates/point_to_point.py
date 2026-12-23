from __future__ import annotations

from fabricgym._domain.fabric.graph import ExpandedGraph, GraphLink, GraphNode, NodeRole
from fabricgym._domain.fabric.templates.registry import TemplateDefinition, TemplateParam


class PointToPointTemplate:
    """Point-to-point topology template.

    Two hosts, `host1` and `host2`, cabled directly with no switch between
    them: the smallest topology, for checking a workload or a NIC pair in
    isolation. Registered as `point_to_point` (`point-to-point` on the CLI).

    Since: v1.0.0
    """

    def expand(self, *, hosts: int = 2) -> ExpandedGraph:
        """Expand to two hosts joined by one link on port 1 of each.

        Args:
            hosts: Must be 2; present so the size parameter is explicit.

        Raises:
            ValueError: If `hosts` is not 2.
        """
        if hosts != 2:
            raise ValueError(f"point-to-point requires exactly 2 hosts, got {hosts}")
        nodes = [
            GraphNode(name="host1", role=NodeRole.HOST, tier=0),
            GraphNode(name="host2", role=NodeRole.HOST, tier=0),
        ]
        links = [
            GraphLink(src_node="host1", src_port=1, dst_node="host2", dst_port=1),
        ]
        return ExpandedGraph(nodes=nodes, links=links)


template_definition = TemplateDefinition(
    vendor="keysight",
    name="point_to_point",
    description="Direct 2-host link with no switches",
    params=[
        TemplateParam(
            name="hosts",
            type=int,
            default=2,
            help="Number of hosts (must be 2)",
            min_value=2,
            max_value=2,
        ),
    ],
    template_factory=PointToPointTemplate,
)
