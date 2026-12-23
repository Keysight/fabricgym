"""The containerlab-sonic-vm-frr example renders as vrnetlab VMs wired as ethN
and configured over SSH (no exec lines)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tests.integration.fabric.test_import_self_consistency import _render_fabric

REPO = Path(__file__).resolve().parents[3]


@pytest.mark.integration
def test_sonic_vm_example_renders_as_vms_configured_over_ssh():
    bound, _graph, rendered = _render_fabric(
        REPO / "fabric" / "examples" / "containerlab-sonic-vm-frr.yaml", [REPO / "fabric"]
    )
    switches = [n for n in bound.nodes if n.role.value in ("spine", "leaf")]
    assert switches and {n.kind for n in switches} == {"sonic-vm"}
    nodes = yaml.safe_load(rendered.clab_yaml)["topology"]["nodes"]
    for n in switches:
        assert nodes[n.name]["kind"] == "sonic-vm"
        assert nodes[n.name]["image"] == "vrnetlab/sonic_sonic-vs:202511"
        assert "exec" not in nodes[n.name]
    switch_names = {n.name for n in switches}
    for link in yaml.safe_load(rendered.clab_yaml)["topology"]["links"]:
        for end in link["endpoints"]:
            node, port = end.split(":")
            if node in switch_names:
                assert port.startswith("eth"), end


@pytest.mark.integration
def test_each_sonic_vm_is_given_its_own_hostname():
    """Every VM boots as `sonic`. LLDP neighbors, and so `fabric discover` and
    deploy's drift check, tell switches apart only by hostname, so each one
    sets its node name (run over SSH after the prepare step's config reload)."""
    bound, _graph, _rendered = _render_fabric(
        REPO / "fabric" / "examples" / "containerlab-sonic-vm-frr.yaml", [REPO / "fabric"]
    )
    switches = [n for n in bound.nodes if n.kind == "sonic-vm"]
    assert switches
    for n in switches:
        assert f"config hostname {n.name}" in n.global_config
