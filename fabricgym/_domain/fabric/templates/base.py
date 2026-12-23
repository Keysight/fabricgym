from __future__ import annotations

from typing import Protocol

from fabricgym._domain.fabric.graph import ExpandedGraph


class TopologyTemplate(Protocol):
    """Base class/protocol that topology templates implement.

    A template turns a handful of size parameters into the logical graph of
    named nodes and numbered ports that every later stage (binding, address
    allocation, deploy) works from. It knows nothing about devices or
    platforms. Ship one by wrapping it in a [TemplateDefinition][] and
    registering that (see [register][fabricgym.fabric.templates.register]).

    Since: v1.0.0
    """

    def expand(self, **params: int) -> ExpandedGraph:
        """Build the logical graph for one set of size parameters.

        Receives the fabric spec's `size:` keys as keyword arguments, and
        only those: parameters the spec leaves out take the method's own
        Python defaults. Port numbers on each node start at 1 and must be
        unique per node. Node names must be unique, and every link must name
        existing nodes; the returned graph enforces both.

        Args:
            **params: Size parameters, e.g. `spines=2, leaves=4`.

        Returns:
            The expanded graph of nodes (with role, tier and group) and links.

        Raises:
            ValueError: If a parameter is out of range for this template.
        """
        ...
