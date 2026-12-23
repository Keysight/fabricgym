"""MatchResult and AssignedNode: domain types produced by InventoryMatcher.

These live in the domain layer (not infrastructure) so TopologyBuilder —
which resides in the application layer — can depend on them without
violating clean-architecture's `application → domain ← infrastructure`
rule. The matcher itself (which orchestrates per-template-graph work)
stays in infrastructure.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from fabricgym._domain.fabric.gnmi import GnmiConfig
from fabricgym._domain.fabric.graph import NodeRole


class AssignedNode(BaseModel):
    """An inventory node after the matcher has applied the cascade.

    `kind` and `credentials` are guaranteed non-None (the matcher
    resolves them via `PhysicalInventory.kind_for` / `credentials_for`).
    `host` is copied verbatim from the inventory entry; `control_address`
    is the optional dial override carried from the inventory entry. `vrf`
    is populated when the chosen NIC appears in the inventory's
    `vrf_per_interface` (host nodes only); switches always have vrf=None.
    `gnmi` is copied verbatim from the inventory entry and flows on to
    `BoundNode.gnmi`; it's only meaningful on switch entries today.
    """

    model_config = ConfigDict(frozen=True)

    role: NodeRole
    host: str
    control_address: str | None = None
    kind: str
    credentials: str
    vrf: str | None = None
    gnmi: GnmiConfig | None = None


class MatchResult(BaseModel):
    """Result of matching a template graph against a physical inventory.

    In-memory lookup struct only. `interface_names` uses tuple keys so
    `model_dump(mode="json")` is NOT supported — callers that need to
    log or serialize this should format fields individually.

    `physical_to_inv_key` maps each template-graph node name to the
    inventory key it was matched against. TopologyBuilder uses this to
    look up per-node inventory overrides (e.g. `l1_speed_mode`) that
    should beat the device-profile default at bind time. Defaults to an
    empty dict so legacy MatchResult literals remain valid.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    node_assignments: dict[str, AssignedNode]
    interface_names: dict[tuple[str, int], str]
    physical_to_inv_key: dict[str, str] = {}
