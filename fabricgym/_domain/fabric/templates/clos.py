from __future__ import annotations

from collections.abc import Callable
from typing import Union

from fabricgym._domain.fabric.graph import ExpandedGraph, GraphLink, GraphNode, NodeRole
from fabricgym._domain.fabric.templates.registry import TemplateDefinition, TemplateParam

UplinksSpec = Union[int, dict[str, dict[str, int]]]


class ClosTemplate:
    """Clos (leaf-spine) topology template.

    Every spine links to every leaf, and with `super_spines` > 0 every
    super-spine links to every spine, giving a 3-tier fabric. Hosts are
    single-homed: each leaf gets `hosts_per_leaf` hosts, grouped under it.
    Registered as `clos`.

    Since: v1.0.0
    """

    def expand(
        self,
        *,
        spines: int,
        leaves: int,
        hosts_per_leaf: int,
        super_spines: int = 0,
        uplinks_per_spine_leaf_pair: UplinksSpec = 1,
    ) -> ExpandedGraph:
        """Expand to super-spines, spines, leaves and hosts.

        Nodes are named `superspine<i>`, `spine<i>`, `leaf<i>` and
        `host<i>` (hosts numbered across all leaves). On each switch, ports
        go to the tier above first, then to the tier below.

        Args:
            spines: Number of spine switches; at least 1.
            leaves: Number of leaf switches; at least 1.
            hosts_per_leaf: Hosts attached to each leaf; 0 or more.
            super_spines: Number of super-spine switches; 0 (the default)
                for a 2-tier fabric.
            uplinks_per_spine_leaf_pair: Parallel links between each spine
                and leaf. An int applies to every pair; a nested dict
                `{spine: {leaf: count}}` sets pairs individually, with
                unlisted pairs getting 1. Every count must be at least 1.

        Raises:
            ValueError: If a count is out of range.
        """
        if spines < 1:
            raise ValueError(f"spines must be >= 1, got {spines}")
        if leaves < 1:
            raise ValueError(f"leaves must be >= 1, got {leaves}")
        if hosts_per_leaf < 0:
            raise ValueError(f"hosts_per_leaf must be >= 0, got {hosts_per_leaf}")
        if super_spines < 0:
            raise ValueError(f"super_spines must be >= 0, got {super_spines}")

        uplinks_for = self._uplink_resolver(uplinks_per_spine_leaf_pair)

        nodes: list[GraphNode] = []
        links: list[GraphLink] = []

        # Super-spine nodes (tier 2)
        for i in range(1, super_spines + 1):
            nodes.append(GraphNode(name=f"superspine{i}", role=NodeRole.SUPER_SPINE, tier=2))

        for i in range(1, spines + 1):
            nodes.append(GraphNode(name=f"spine{i}", role=NodeRole.SPINE, tier=1))
        for i in range(1, leaves + 1):
            nodes.append(GraphNode(name=f"leaf{i}", role=NodeRole.LEAF, tier=0))

        host_num = 1
        for leaf_i in range(1, leaves + 1):
            for _ in range(hosts_per_leaf):
                nodes.append(
                    GraphNode(
                        name=f"host{host_num}", role=NodeRole.HOST, tier=-1, group=f"leaf{leaf_i}"
                    )
                )
                host_num += 1

        # Super-spine to spine links (full mesh)
        for ss_i in range(1, super_spines + 1):
            for spine_i in range(1, spines + 1):
                links.append(
                    GraphLink(
                        src_node=f"superspine{ss_i}",
                        src_port=spine_i,
                        dst_node=f"spine{spine_i}",
                        dst_port=ss_i,
                    )
                )

        # Spine-to-leaf: K parallel links per (spine, leaf) pair. Port indices on each node
        # advance monotonically so they stay unique across pairs and across pair sizes.
        spine_next_port = {f"spine{i}": super_spines + 1 for i in range(1, spines + 1)}
        leaf_next_port = {f"leaf{i}": 1 for i in range(1, leaves + 1)}
        for spine_i in range(1, spines + 1):
            for leaf_i in range(1, leaves + 1):
                spine_name = f"spine{spine_i}"
                leaf_name = f"leaf{leaf_i}"
                for _ in range(uplinks_for(spine_name, leaf_name)):
                    links.append(
                        GraphLink(
                            src_node=spine_name,
                            src_port=spine_next_port[spine_name],
                            dst_node=leaf_name,
                            dst_port=leaf_next_port[leaf_name],
                        )
                    )
                    spine_next_port[spine_name] += 1
                    leaf_next_port[leaf_name] += 1

        # Leaf to host links — continue allocating ports after spine-facing ones
        host_num = 1
        for leaf_i in range(1, leaves + 1):
            leaf_name = f"leaf{leaf_i}"
            for _ in range(hosts_per_leaf):
                links.append(
                    GraphLink(
                        src_node=leaf_name,
                        src_port=leaf_next_port[leaf_name],
                        dst_node=f"host{host_num}",
                        dst_port=1,
                    )
                )
                leaf_next_port[leaf_name] += 1
                host_num += 1

        return ExpandedGraph(nodes=nodes, links=links)

    @staticmethod
    def _uplink_resolver(spec: UplinksSpec) -> Callable[[str, str], int]:
        if isinstance(spec, int):
            if spec < 1:
                raise ValueError(f"uplinks_per_spine_leaf_pair must be >= 1, got {spec}")
            return lambda _s, _l: spec
        for spine_name, leaf_counts in spec.items():
            for leaf_name, count in leaf_counts.items():
                if count < 1:
                    raise ValueError(
                        f"uplinks_per_spine_leaf_pair[{spine_name!r}][{leaf_name!r}] "
                        f"must be >= 1, got {count}"
                    )
        return lambda spine, leaf: spec.get(spine, {}).get(leaf, 1)


template_definition = TemplateDefinition(
    vendor="keysight",
    name="clos",
    description="2- or 3-tier Clos fabric with optional super-spine layer",
    params=[
        TemplateParam(
            name="super_spines",
            type=int,
            default=0,
            help="Number of super-spine switches (0 for 2-tier)",
            min_value=0,
        ),
        TemplateParam(
            name="spines", type=int, default=..., help="Number of spine switches", min_value=1
        ),
        TemplateParam(
            name="leaves", type=int, default=..., help="Number of leaf switches", min_value=1
        ),
        TemplateParam(
            name="hosts_per_leaf",
            type=int,
            default=0,
            help="Hosts connected to each leaf switch",
            min_value=0,
        ),
        TemplateParam(
            name="uplinks_per_spine_leaf_pair",
            type=int,
            default=1,
            help="Parallel links between each spine-leaf pair (default 1). "
            "Dict-valued per-pair override is supported via the Python API only.",
            min_value=1,
        ),
    ],
    template_factory=ClosTemplate,
)
