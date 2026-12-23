"""Scenario table for the containerlab regression suite.

Each scenario deploys a shipped single-file example from fabric/examples/
onto real containerlab. `tier` names the image a scenario needs, which
decides where it can run (tests/clab/README.md):
  linux    — plain linux-container nodes, runs anywhere Docker does
  sonic    — docker-sonic-vs (amd64 hosts with the image loaded)
  sonic-vm — vrnetlab SONiC VMs (Linux hosts with KVM and the image)
A future vrnetlab NOS gets its own image-named tier (e.g. nxos-vm).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Scenario:
    name: str  # fabric name in the spec == containerlab lab name
    spec: str  # repo-relative path to the single-file FabricSpec
    tier: str
    deploy_timeout: int = 600  # `fabric deploy` subprocess timeout, seconds
    image: str | None = None  # image tag the preflight requires (None: pulled on demand)


SCENARIOS: dict[str, Scenario] = {
    "containerlab-linux-static": Scenario(
        "containerlab-linux-static", "fabric/examples/containerlab-linux-static.yaml", "linux"
    ),
    "containerlab-linux-bgp": Scenario(
        "containerlab-linux-bgp", "fabric/examples/containerlab-linux-bgp.yaml", "linux"
    ),
    "link-failure-clos": Scenario(
        "link-failure-clos", "fabric/examples/link-failure-clos.yaml", "linux"
    ),
    "containerlab-sonic-frr": Scenario(
        "containerlab-sonic-frr",
        "fabric/examples/containerlab-sonic-frr.yaml",
        "sonic",
        deploy_timeout=600,
        image="docker-sonic-vs:202505",
    ),
    # Boot, factory-config strip, `config reload` and the swss/bgp wait:
    # about 6 min on a 48-core KVM host; the deployer itself allows 900 s for SSH readiness.
    "containerlab-sonic-vm-frr": Scenario(
        "containerlab-sonic-vm-frr",
        "fabric/examples/containerlab-sonic-vm-frr.yaml",
        "sonic-vm",
        deploy_timeout=1500,
        image="vrnetlab/sonic_sonic-vs:202511",
    ),
}
