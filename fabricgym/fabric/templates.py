"""Topology template plugin API (template plugin authors).

Canonical import style: ``from fabricgym.fabric import templates``.

A template is a fabric shape: given a few size parameters, its
``expand()`` names the switches and hosts and says which ports connect
them. A fabric spec picks one with ``topology:`` and sizes it with
``size:``; everything after that (binding nodes to profiles, allocating
addresses, deploying) works from the graph ``expand()`` returns.

A plugin publishes a
[`TemplateDefinition`][fabricgym.fabric.templates.TemplateDefinition],
whose [`TemplateParam`][fabricgym.fabric.templates.TemplateParam]s are the
size keys ``fabricgym fabric init`` and ``build`` accept, under the
``fabricgym.fabric.templates`` entry-point group. Its factory returns a
[`TopologyTemplate`][fabricgym.fabric.templates.TopologyTemplate], whose
``expand()`` returns an
[`ExpandedGraph`][fabricgym.fabric.templates.ExpandedGraph] of
[`GraphNode`][fabricgym.fabric.templates.GraphNode]s and
[`GraphLink`][fabricgym.fabric.templates.GraphLink]s.
[`register`][fabricgym.fabric.templates.register] adds one at run time
instead, for a test or a script. The four built-in shapes,
[`ClosTemplate`][fabricgym.fabric.templates.ClosTemplate],
[`FlatTemplate`][fabricgym.fabric.templates.FlatTemplate],
[`PointToPointTemplate`][fabricgym.fabric.templates.PointToPointTemplate]
and [`RailOptimizedTemplate`][fabricgym.fabric.templates.RailOptimizedTemplate],
are plugins like any other.
"""

from typing import TYPE_CHECKING

from fabricgym._lazy import ExportMap, lazy_exports

_REGISTRY = "fabricgym._domain.fabric.templates.registry"

_GRAPH = "fabricgym._domain.fabric.graph"

_EXPORTS: ExportMap = {
    "ExpandedGraph": _GRAPH,
    "GraphLink": _GRAPH,
    "GraphNode": _GRAPH,
    "TemplateDefinition": _REGISTRY,
    "TemplateParam": _REGISTRY,
    "TopologyTemplate": "fabricgym._domain.fabric.templates.base",
    "ClosTemplate": "fabricgym._domain.fabric.templates.clos",
    "FlatTemplate": "fabricgym._domain.fabric.templates.flat",
    "PointToPointTemplate": "fabricgym._domain.fabric.templates.point_to_point",
    "RailOptimizedTemplate": "fabricgym._domain.fabric.templates.rail_optimized",
}
__all__ = sorted([*_EXPORTS, "register"])
__getattr__, __dir__ = lazy_exports(globals(), _EXPORTS)


def register(definition: "TemplateDefinition") -> None:
    """Register a topology template definition with FabricGym's default registry.

    Use this to add a template at run time, e.g. in a test or a script. An
    installed plugin should instead expose its [TemplateDefinition][] under
    the `fabricgym.fabric.templates` entry-point group; FabricGym discovers
    those itself, and skips (with a warning) any that fail to load.

    Args:
        definition: The template to add. Its `vendor.name` must not already
            be registered.

    Raises:
        ValueError: If a template with the same qualified name is already
            registered.

    Example:
        ```python
        from fabricgym.fabric import NodeRole, templates
        from fabricgym.fabric.templates import ExpandedGraph, GraphLink, GraphNode


        class StarTemplate:
            def expand(self, *, hosts: int = 3) -> ExpandedGraph:
                if hosts < 1:
                    raise ValueError(f"hosts must be >= 1, got {hosts}")
                nodes = [GraphNode(name="hub", role=NodeRole.LEAF, tier=0)]
                links = []
                for i in range(1, hosts + 1):
                    nodes.append(
                        GraphNode(name=f"host{i}", role=NodeRole.HOST, tier=-1, group="hub")
                    )
                    links.append(
                        GraphLink(src_node="hub", src_port=i, dst_node=f"host{i}", dst_port=1)
                    )
                return ExpandedGraph(nodes=nodes, links=links)


        templates.register(
            templates.TemplateDefinition(
                vendor="example",
                name="star",
                description="One switch with hosts around it",
                params=[
                    templates.TemplateParam(
                        name="hosts", type=int, default=3, help="Hosts on the hub", min_value=1
                    )
                ],
                template_factory=StarTemplate,
            )
        )
        ```

    Since: v1.0.0
    """
    from fabricgym._domain.fabric.templates.registry import default_registry

    default_registry.register(definition)


if TYPE_CHECKING:
    from fabricgym._domain.fabric.graph import (  # noqa: F401
        ExpandedGraph,
        GraphLink,
        GraphNode,
    )
    from fabricgym._domain.fabric.templates.base import TopologyTemplate  # noqa: F401
    from fabricgym._domain.fabric.templates.clos import ClosTemplate  # noqa: F401
    from fabricgym._domain.fabric.templates.flat import FlatTemplate  # noqa: F401
    from fabricgym._domain.fabric.templates.point_to_point import (  # noqa: F401
        PointToPointTemplate,
    )
    from fabricgym._domain.fabric.templates.rail_optimized import (  # noqa: F401
        RailOptimizedTemplate,
    )
    from fabricgym._domain.fabric.templates.registry import (  # noqa: F401
        TemplateDefinition,
        TemplateParam,
    )
