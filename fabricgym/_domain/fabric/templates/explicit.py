"""Wrap a pre-built ExpandedGraph as a TopologyTemplate so `topology: explicit`
rejoins the pipeline at the same seam the shipped templates use."""

from __future__ import annotations

from fabricgym._domain.fabric.graph import ExpandedGraph
from fabricgym._domain.fabric.templates.registry import TemplateDefinition


class ExplicitTemplate:
    def __init__(self, graph: ExpandedGraph) -> None:
        self._graph = graph

    def expand(self, **params: int) -> ExpandedGraph:
        if params:
            raise ValueError(f"explicit topology takes no size params, got {params!r}")
        return self._graph


def explicit_template_definition(graph: ExpandedGraph) -> TemplateDefinition:
    return TemplateDefinition(
        vendor="keysight",
        name="explicit",
        description="Explicit node/link graph authored in the fabric spec",
        params=[],
        template_factory=lambda: ExplicitTemplate(graph),
    )
