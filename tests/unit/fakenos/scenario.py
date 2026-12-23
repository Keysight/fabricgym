"""Deploy, drift, attest and destroy fakenos fabrics; write what happened as JSON.

Run as ``python -m tests.unit.fakenos.scenario OUT.json`` by
`test_core_without_sonic.py`. The process-wide NOS registry is replaced
before any deploy code is imported, so the ``sonic`` entry point is never
loaded.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fabricgym._infrastructure.fabric import nos_registry
from fabricgym._infrastructure.fabric.nos.linux import LINUX_DEFINITION
from tests.unit.fakenos.driver import FAKENOS_DEFINITION, LAB


def _registry() -> nos_registry.NosRegistry:
    registry = nos_registry.NosRegistry()
    registry.register(FAKENOS_DEFINITION, "fabricgym")
    registry.register(LINUX_DEFINITION, "fabricgym")
    return registry


def _calls_since(start: int) -> dict[str, list[str]]:
    """Per node, the methods called since `start`; node-less calls count for each."""
    calls = LAB.calls[start:]
    nodes = sorted({n for _, n in calls if n})
    return {node: [m for m, n in calls if n in (node, "")] for node in nodes}


def _bundled_pair() -> Any:
    from fabricgym._domain.fabric.bound import BoundInterface, BoundLink, BoundNode, BoundTopology
    from fabricgym._domain.fabric.graph import NodeRole
    from fabricgym._domain.fabric.spec import L2Config

    def leaf(name: str, peer: str) -> BoundNode:
        return BoundNode(
            name=name,
            role=NodeRole.LEAF,
            tier=1,
            profile="p",
            kind="fakenos",
            nos_version="1",
            interfaces=[
                BoundInterface(name=p, port_index=i, peer=peer, peer_port=p)
                for i, p in enumerate(["eth1", "eth2"], start=1)
            ],
            defaults={"mtu": 9100},
            credential_ref="host-cred",
            host=f"{name}.test.local",
            convergence="permissive",
            l2=L2Config(vlan=3, member_links="all"),
        )

    return BoundTopology(
        name="t",
        template="flat",
        params={},
        platform="physical",
        nodes=[leaf("leaf1", "leaf2"), leaf("leaf2", "leaf1")],
        links=[
            BoundLink(src_node="leaf1", src_port=p, dst_node="leaf2", dst_port=p)
            for p in ("eth1", "eth2")
        ],
    )


def _deployer() -> Any:
    from fabricgym._domain.fabric.platform import KindMapping
    from fabricgym._infrastructure.fabric.physical_deployer import PhysicalPlatformDeployer
    from tests.unit.infrastructure.fabric.helpers import make_credential_store, physical_platform

    platform = physical_platform()
    mappings = {
        **platform.kind_mappings,
        "fakenos": KindMapping(config_method="ssh", telemetry="none"),
    }
    return PhysicalPlatformDeployer(
        mapping=platform.model_copy(update={"kind_mappings": mappings}),
        credential_store=make_credential_store(),
        sleep=lambda _s: None,
    )


def _executors(bound: Any) -> tuple[Any, Any]:
    from fabricgym._infrastructure.fabric.physical_deployer import build_node_executors
    from tests.unit.infrastructure.fabric.helpers import make_credential_store

    return build_node_executors(bound, make_credential_store())


def _permissive() -> dict[str, Any]:
    from fabricgym._infrastructure.fabric.drift_checker import DriftChecker

    bound = _bundled_pair()
    LAB.wire(bound)
    before = {n: LAB.device(n).snapshot() for n in ("leaf1", "leaf2")}
    deployer = _deployer()

    start = len(LAB.calls)
    deployed = deployer.deploy(bound)
    deploy_calls = _calls_since(start)
    after_deploy = {n: LAB.device(n).snapshot() for n in ("leaf1", "leaf2")}
    batches = {n: LAB.device(n).batches for n in ("leaf1", "leaf2")}

    executors, adapters = _executors(bound)
    checker = DriftChecker()
    hostnames = checker.verify(bound, executors, adapters)
    clean = checker.verify_desired(bound, executors, adapters)
    removed = LAB.device("leaf1").tables["vlan_member"].pop("3|bond1")
    dirty = checker.verify_desired(bound, executors, adapters)
    LAB.device("leaf1").tables["vlan_member"]["3|bond1"] = removed

    start = len(LAB.calls)
    deployer.destroy(deployed)
    return {
        "before_deploy": before,
        "deploy_calls": deploy_calls,
        "after_deploy": after_deploy,
        "batches": batches,
        "stash": deployed.platform_stash["physical"],
        "drift": {"hostnames": hostnames, "clean": clean, "dirty": dirty},
        "destroy_calls": _calls_since(start),
        "after_destroy": {n: LAB.device(n).snapshot() for n in ("leaf1", "leaf2")},
        "destroyed": deployed.state.value == "destroyed",
    }


def _strict() -> dict[str, Any]:
    from fabricgym._infrastructure.fabric.drift_checker import DriftChecker
    from tests.unit.infrastructure.fabric.helpers import make_bound_l2

    bound = make_bound_l2(convergence="strict", kind="fakenos")
    LAB.wire(bound)
    device = LAB.device("leaf1")
    device.tables = {"vlan": {"100": "present"}}  # another operator's VLAN
    # The membership never lands, so the whole-file attestation fails.
    device.drop_on_apply = {("vlan_member", "3|eth1")}
    deployer = _deployer()

    start = len(LAB.calls)
    deployed = deployer.deploy(bound)
    deploy_calls = _calls_since(start)
    after_deploy = device.snapshot()

    stash = deployed.platform_stash["physical"]
    executors, adapters = _executors(bound)
    checker = DriftChecker()
    clean = checker.verify_attestation(bound, executors, adapters, stash["deploy_baselines"])
    device.tables["vlan"]["200"] = "present"  # out-of-scope change
    dirty = checker.verify_attestation(bound, executors, adapters, stash["deploy_baselines"])

    # Teardown undoes our ops, sees VLAN 200 still differs from the
    # baseline, and replaces the config with the baseline.
    start = len(LAB.calls)
    deployer.destroy(deployed)
    return {
        "deploy_calls": deploy_calls,
        "after_deploy": after_deploy,
        "stash": stash,
        "drift": {"clean": clean, "dirty": dirty},
        "destroy_calls": _calls_since(start),
        "after_destroy": device.snapshot(),
        "destroyed": deployed.state.value == "destroyed",
    }


def main(out: Path) -> None:
    registry = _registry()
    with patch.object(nos_registry, "default_nos_registry", return_value=registry):
        result = {
            "registry": [d.qualified_name for d in registry.definitions()],
            "permissive": _permissive(),
            "strict": _strict(),
            "sonic_modules": sorted(m for m in sys.modules if m.startswith("fabricgym.sonic")),
        }
    out.write_text(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
