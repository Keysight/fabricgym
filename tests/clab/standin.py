"""Stand-in physical fabric files over a running sonic-vm lab.

The VMs of the containerlab-sonic-vm-frr lab are driven as physical SONiC
switches: a 2x2 clos spec (no hosts), a `where: physical` site binding each
switch as `{name, ip}` (its node name and its management address from the
clab deployed topology), and a credentials store with the platform's login.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import pytest
import yaml

from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._domain.fabric.discovered import discovered_path

from .harness import DeployedLab
from .sonic_vm import SWITCH_ROLES, switches, vm_access

CREDENTIALS = "standin"
# Pools distinct from the clab lab's (10.0.0.0/16, 10.1.0.0/16), so an
# allocate deploy visibly re-addresses the VMs.
ALLOCATE_POOLS = {"fabric_base": "10.20.0.0/16", "host_base": "10.21.0.0/16"}


@dataclass(frozen=True)
class StandIn:
    spec: Path
    site: Path
    site_name: str
    credentials: str
    target: str  # "<fabric>@<site>": the bound and deployed label

    def deployed_path(self, sandbox: Path) -> Path:
        return sandbox / "fabric" / "deployed" / f"{self.target}.yaml"

    def bound_path(self, sandbox: Path) -> Path:
        return sandbox / "fabric" / "bound" / f"{self.target}.yaml"

    def discovered_path(self, sandbox: Path) -> Path:
        return discovered_path(self.site_name, sandbox / "fabric")


@dataclass
class PhaseState:
    """What the ordered sonic-vm phases hand each other within one session."""

    done: set[str] = field(default_factory=set)
    adopt: StandIn | None = None
    allocate: StandIn | None = None
    drift_leaf: str | None = None


def require_phase(phases: PhaseState, step: str) -> None:
    if step not in phases.done:
        pytest.fail(
            f"precondition: step {step!r} did not complete in this session (an earlier "
            "test failed or was not selected); the sonic-vm phases share one lab and run in "
            "file order"
        )


def fabric_cables(deployed: DeployedTopology) -> set[frozenset[tuple[str, str]]]:
    """The deployed topology's spine–leaf links, as unordered endpoint pairs."""
    roles = {n.name: n.role for n in deployed.nodes}
    return {
        frozenset({(n.name, i.name), (i.peer, i.peer_port)})
        for n in deployed.nodes
        if n.role in SWITCH_ROLES
        for i in n.interfaces
        if roles[i.peer] in SWITCH_ROLES
    }


def write_standin(lab: DeployedLab, mode: Literal["adopt", "allocate"]) -> StandIn:
    """Write the stand-in spec, site and credentials into the lab's sandbox.

    adopt: the site lists no cables; `fabric discover` must find them.
    allocate: the site carries the clab lab's cables and the spec its own pools.
    """
    sandbox = lab.sandbox
    fabric, site_name = "standin-sonic", f"standin-{mode}"
    out = sandbox / "standin" / mode
    out.mkdir(parents=True, exist_ok=True)

    spec: dict = {
        "fabric": fabric,
        "topology": "clos",
        "size": {"spines": 2, "leaves": 2, "hosts_per_leaf": 0},
        "roles": {
            "spine": {"nos": "sonic", "routing": "frr-bgp"},
            "leaf": {"nos": "sonic", "routing": "frr-bgp"},
        },
    }
    nodes = switches(lab)
    inventory: dict = {
        "credentials": CREDENTIALS,
        "spines": [
            {"name": n.name, "ip": n.control_address} for n in nodes if n.name.startswith("spine")
        ],
        "leaves": [
            {"name": n.name, "ip": n.control_address} for n in nodes if n.name.startswith("leaf")
        ],
    }
    site: dict = {"site": site_name, "where": "physical", "inventory": inventory}
    if mode == "allocate":
        spec["addressing"] = dict(ALLOCATE_POOLS)
        site["addressing"] = {"mode": "allocate"}
        inventory["cables"] = [
            {"a": list(a), "b": list(b)}
            for a, b in sorted(tuple(sorted(pair)) for pair in fabric_cables(lab.deployed))
        ]

    spec_path, site_path = out / f"{fabric}.yaml", out / f"{site_name}.yaml"
    spec_path.write_text(yaml.safe_dump(spec, sort_keys=False))
    site_path.write_text(yaml.safe_dump(site, sort_keys=False))

    access = vm_access()
    creds = sandbox / "fabric" / "credentials" / f"{CREDENTIALS}.yaml"
    creds.parent.mkdir(parents=True, exist_ok=True)
    creds.write_text(
        yaml.safe_dump(
            {
                "file_kind": "credentials",
                "credentials": {
                    CREDENTIALS: {
                        "method": "password",
                        "username": access.username,
                        "password": access.password,
                    }
                },
            }
        )
    )
    return StandIn(spec_path, site_path, site_name, CREDENTIALS, f"{fabric}@{site_name}")
