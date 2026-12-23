"""Hierarchical workload progress events.

Plugins emit ProgressEvents via RuntimeContext.progress(...) to surface
in-flight progress (size N of M, iteration K of L). The broker turns
these into ETA-annotated bars or structured log lines for the operator.

This module is intentionally tiny and dependency-free — events are the
contract between plugins and fabricgym's progress subsystem, so adding
imports here grows the plugin API surface.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ProgressLevel:
    """One level of a hierarchical progress event.

    Plugins emit one or more of these per event. Outer levels first
    (e.g. ``[ProgressLevel("size", ...), ProgressLevel("iter", ...)]``).

    Since: v1.0.0
    """

    label: str
    """Name of the loop this level counts, e.g. ``"size"``, ``"iteration"``
    or ``"trial"``. Keep it stable across events: the ETA estimate tracks
    each label separately, it becomes the field name in log lines, and
    impairment triggers anchor on it (see
    [`WorkloadDefinition.event_fidelity`][fabricgym.workloads.WorkloadDefinition])."""
    current: int
    """Position within ``total``, from 0 to ``total`` inclusive: the
    1-based number of the step being reported ("3" in "size 3 of 5"), or 0
    before the first. A rise of exactly one counts as one step for the ETA
    estimate; a drop on an inner level marks the outer level moving on."""
    total: int
    """Number of steps at this level; at least 1."""
    detail: str | None = None
    """Optional free text shown beside the count, e.g. ``"8 MB"`` for the
    current message size. None shows the count alone."""


@dataclass(frozen=True)
class ProgressEvent:
    """A single progress update, hierarchical by levels.

    Validation runs at construction; the broker catches the ValueError
    and never lets a malformed event abort a real workload.

    Since: v1.0.0
    """

    levels: tuple[ProgressLevel, ...]
    """The levels, outermost first; at least one. Every level must satisfy
    ``total >= 1`` and ``0 <= current <= total`` or construction raises
    ValueError."""

    def __post_init__(self) -> None:
        if not self.levels:
            raise ValueError("ProgressEvent.levels must be non-empty")
        for lv in self.levels:
            if lv.total < 1 or not (0 <= lv.current <= lv.total):
                raise ValueError(
                    f"ProgressLevel(label={lv.label!r}) out of bounds: "
                    f"current={lv.current}, total={lv.total}"
                )

    @classmethod
    def of(cls, *triples: tuple) -> "ProgressEvent":
        """Build from positional triples/4-tuples.

        Examples:
            ProgressEvent.of(("size", 3, 5, "8 MB"), ("iter", 7, 20))
        """
        levels = tuple(ProgressLevel(*t) for t in triples)
        return cls(levels=levels)
