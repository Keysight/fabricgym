"""Single-file contract scenarios: one per shipped fabric example.

Each scenario is a single-file FabricSpec under fabric/examples/, paired with
the site its header names (see tests/fabric_examples_helpers.py). The contract
resolves each via `fabricgym fabric build` and pins the resulting BoundTopology.
"""

from __future__ import annotations

from dataclasses import dataclass

from tests.fabric_examples_helpers import shipped_examples


@dataclass(frozen=True)
class Scenario:
    name: str
    spec: str
    site: str | None = None  # site path (fabric+site pair); None == local (containerlab)


SCENARIOS: list[Scenario] = [
    Scenario(e.name, str(e.spec), None if e.site is None else str(e.site))
    for e in shipped_examples()
]
