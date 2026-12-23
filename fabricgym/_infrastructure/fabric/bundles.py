"""Resolve the final name of each desired bundle against what a node
already has (see docs/designs/link-bundling.md, "Resolving the name")."""

from __future__ import annotations

from fabricgym._domain.fabric.desired import LiveNodeState, NodeDesiredState
from fabricgym._infrastructure.fabric.desired_state import port_number, sort_ports
from fabricgym._infrastructure.fabric.nos_adapter import get_adapter


def resolve_bundles(desired: NodeDesiredState, live: LiveNodeState) -> NodeDesiredState:
    """Return `desired` with each bundle's name (and the VLAN member that
    names it) replaced by the name it will have on this node.

    A live bundle holding our members is reused by exactly one of our
    bundles: the one containing the lowest-numbered of our members it holds.
    A bundle that finds no live bundle takes its default name, or the next
    free name when another bundle (live, or already chosen
    here) uses it. A free name is one no live bundle and no already-chosen
    bundle uses; the naming scheme is the driver's.

    Args:
        desired: The node's desired state, with each bundle under its default name.
        live: What the node already has, from the driver's scoped read.

    Returns:
        A copy of `desired` with the bundles and their VLAN memberships renamed.

    Since: v1.0.0
    """
    if not desired.bundles:
        return desired

    # Each live bundle goes to the desired bundle owning its lowest member.
    owner_of_port = {m: i for i, b in enumerate(desired.bundles) for m in b.members}
    owned: dict[int, list[tuple[int, str]]] = {}
    for live_name in {n for p, n in live.port_bundles.items() if p in owner_of_port}:
        ours = sort_ports([p for p, n in live.port_bundles.items() if n == live_name])
        lowest = ours[0]
        owned.setdefault(owner_of_port[lowest], []).append((port_number(lowest), live_name))

    chosen: dict[int, str] = {}
    for index in range(len(desired.bundles)):
        if index in owned:
            chosen[index] = min(owned[index])[1]
    driver = get_adapter(desired.kind)
    taken = set(live.bundle_names) | set(chosen.values())
    # Lowest-numbered groups pick first, so names are deterministic.
    for index in sorted(
        (i for i in range(len(desired.bundles)) if i not in chosen),
        key=lambda i: port_number(sort_ports(desired.bundles[i].members)[0]),
    ):
        name = driver.next_bundle_name(desired.bundles[index].name, taken)
        chosen[index] = name
        taken.add(name)

    renames = {b.name: chosen[i] for i, b in enumerate(desired.bundles)}
    return desired.model_copy(
        update={
            "bundles": [
                b.model_copy(update={"name": chosen[i]}) for i, b in enumerate(desired.bundles)
            ],
            "vlan_members": [
                m.model_copy(update={"port": renames.get(m.port, m.port)})
                for m in desired.vlan_members
            ],
        }
    )
