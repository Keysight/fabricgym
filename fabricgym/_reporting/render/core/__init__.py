"""Core visualization components: themes, types, and shared constants."""

from fabricgym._reporting.render.core.themes import (
    FABRICGYM_TEMPLATE,
    QUALITATIVE_PALETTE,
    TOPOLOGY_COLORS,
    WORKLOAD_COLORS,
    apply_theme,
    get_topology_color,
    get_workload_color,
)
from fabricgym._reporting.render.core.types import Annotation, ReferenceLine

__all__ = [
    "FABRICGYM_TEMPLATE",
    "QUALITATIVE_PALETTE",
    "TOPOLOGY_COLORS",
    "WORKLOAD_COLORS",
    "Annotation",
    "ReferenceLine",
    "apply_theme",
    "get_topology_color",
    "get_workload_color",
]
