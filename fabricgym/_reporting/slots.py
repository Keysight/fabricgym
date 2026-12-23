"""A slot: where interchangeable runs of one experiment are filled
(docs/site/contributing/design/experiments.md#grouping)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Policy = Literal["pick", "combine"]


@dataclass(frozen=True)
class Slot:
    """A place in an experiment that interchangeable runs fill.

    ``id`` names which runs are interchangeable ("t3-200"); ``policy`` says
    whether one of them is chosen (``pick``) or all of them (``combine``);
    ``order`` sorts slots on the page and in the report's run set.

    Since: v1.0.0
    """

    id: str
    """Names the runs that are interchangeable, such as ``"t3-200"``; runs whose
    ``Methodology.slot`` returns the same id fill the same slot."""
    label: str
    """The slot's name on the experiment page and in a compare header."""
    policy: Policy
    """``"pick"`` chooses one finished run (the newest, unless overridden);
    ``"combine"`` chooses every finished run, minus any dropped. Anything
    else raises ``ValueError``."""
    order: tuple = ()
    """Sort key for the slot among its group's slots, compared before
    ``id``; ``()`` sorts first and falls back to ``id`` order. A group whose
    slots' orders cannot be compared with each other (``(1,)`` against
    ``("x",)``) is logged and sorts its slots by ``id`` alone."""

    def __post_init__(self) -> None:
        if self.policy not in ("pick", "combine"):
            raise ValueError(f"slot {self.id!r}: policy must be 'pick' or 'combine'")
