"""Each deployer must propagate BoundNode.gnmi → DeployedNode.gnmi.

Without these tests it's easy to add the schema field but forget the four
deployer call sites, leaving ``gnmi=None`` on every deployed topology.

The ``*_source_propagates_gnmi`` tests are source-text greps, not behavioral
tests: they count ``DeployedNode(`` occurrences against ``gnmi=bnode.gnmi``
occurrences in each deployer file. Crude but adequate while none of the
three deployers have a unit-test fixture that lets us drive a real deploy
end-to-end (physical needs an SSH executor mock; containerlab + nic-host
need address-plan + container/SSH-target context). Replace each with a real
behavioral test as fixtures grow up.
"""

from __future__ import annotations

from pathlib import Path

from fabricgym._domain.fabric.gnmi import GnmiTlsMode


def _propagation_counts(module) -> tuple[int, int]:
    text = Path(module.__file__).read_text()
    return text.count("DeployedNode("), text.count("gnmi=bnode.gnmi")


def test_physical_deployer_source_propagates_gnmi():
    """Source-grep guard for physical_deployer — see module docstring."""
    from fabricgym._infrastructure.fabric import physical_deployer as pd

    count, propagations = _propagation_counts(pd)
    assert propagations >= count, (
        f"physical_deployer has {count} DeployedNode() calls but only {propagations} propagate gnmi"
    )


def test_containerlab_deployer_source_propagates_gnmi():
    """Source-grep guard for containerlab_deployer — see module docstring."""
    from fabricgym._infrastructure.fabric import containerlab_deployer as cd

    count, propagations = _propagation_counts(cd)
    assert propagations >= count


def test_nic_host_deployer_source_propagates_gnmi():
    """Source-grep guard for nic_host_deployer — see module docstring."""
    from fabricgym._infrastructure.fabric import nic_host_deployer as sd

    count, propagations = _propagation_counts(sd)
    assert propagations >= count


def test_deployed_topology_yaml_round_trips_gnmi(tmp_path):
    """Authored deployed yaml with a ``gnmi:`` block loads + saves losslessly.

    Strictly a schema-layer regression anchor (the deployer-output format
    must keep accepting the field); the actual deployer-side propagation is
    covered by the source-grep tests above. Kept in this file so all
    gnmi-deployment-related assertions land together.
    """
    from fabricgym._domain.fabric.deployed import DeployedTopology

    yaml_text = """
file_kind: deployed_topology
name: t
state: deployed
platform: physical-l2
nodes:
  - name: sw1
    role: leaf
    tier: 0
    profile: p
    kind: sonic
    nos_version: '20241211'
    control_address: 192.0.2.10
    interfaces: []
    executor:
      type: ssh
    gnmi:
      port: 50051
      tls_mode: mtls-skip-verify
      credential_ref: lab-mtls
links: []
"""
    src = tmp_path / "t.yaml"
    src.write_text(yaml_text)
    topo = DeployedTopology.load_yaml(src)
    assert topo.nodes[0].gnmi is not None
    assert topo.nodes[0].gnmi.port == 50051
    assert topo.nodes[0].gnmi.tls_mode == GnmiTlsMode.MTLS_SKIP_VERIFY

    out = tmp_path / "t-out.yaml"
    topo.save_yaml(out)
    reloaded = DeployedTopology.load_yaml(out)
    assert reloaded.nodes[0].gnmi == topo.nodes[0].gnmi
