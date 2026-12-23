"""Shared types for visualization framework."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ReferenceLine:
    """A horizontal or vertical reference line on a plot."""

    value: float
    label: str
    color: str = "#808080"
    dash: str = "dash"


@dataclass(frozen=True)
class Annotation:
    """A text annotation on a plot."""

    x: float
    y: float
    text: str
    font_size: int = 12
