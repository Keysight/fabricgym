"""The ``readme-demo`` preset: caps every leaf-spine link, cuts one, on the shipped fabric."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.deployed import (
    DeployedInterface,
    DeployedLink,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._methodologies import record, runner
from fabricgym._methodologies.link_failure.definition import METHODOLOGY, LinkFailureParams
from fabricgym._methodologies.link_failure.methodology import failure_locations
from fabricgym._methodologies.registry import MethodologyRegistry
from tests.fabric_examples_helpers import REPO_FABRIC
from tests.fabric_paths_helpers import pin, pinned_paths

pytestmark = pytest.mark.unit

PRESET = METHODOLOGY.presets[0]
LINKS = {(n, i) for n in ("leaf1", "leaf2", "spine1", "spine2") for i in ("eth1", "eth2")}


def _deployed(bound: BoundTopology) -> DeployedTopology:
    """The bound topology as a live containerlab deployment, without deploying."""
    nodes = [
        DeployedNode(
            name=n.name,
            role=n.role,
            tier=n.tier,
            group=n.group,
            profile=n.profile,
            kind=n.kind,
            nos_version=n.nos_version,
            control_address=f"clab-t-{n.name}",
            interfaces=[
                DeployedInterface(name=i.name, peer=i.peer, peer_port=i.peer_port)
                for i in n.interfaces
            ],
            executor=ExecutorConfig.model_validate(
                {"type": "docker", "container_id": f"clab-t-{n.name}"}
            ),
        )
        for n in bound.nodes
    ]
    links = [
        DeployedLink(
            src_node=link.src_node,
            src_port=link.src_port,
            dst_node=link.dst_node,
            dst_port=link.dst_port,
        )
        for link in bound.links
    ]
    return DeployedTopology(
        name=bound.name,
        state=DeploymentState.DEPLOYED,
        platform="containerlab",
        nodes=nodes,
        links=links,
    )


@pytest.fixture
def topology(tmp_path, monkeypatch) -> DeployedTopology:
    from fabricgym._cli.fabric import fabric_app

    pin(monkeypatch, pinned_paths(REPO_FABRIC))
    out = tmp_path / "bound.yaml"
    assert PRESET.fabric is not None
    spec = REPO_FABRIC / PRESET.fabric
    result = CliRunner().invoke(fabric_app, ["build", str(spec), "--output", str(out)])
    assert result.exit_code == 0, result.stdout
    return _deployed(BoundTopology.load_yaml(out))


def test_the_methodology_publishes_exactly_this_preset():
    assert [p.name for p in METHODOLOGY.presets] == ["readme-demo"]
    assert PRESET.fabric == "examples/link-failure-clos.yaml"


def test_params_validate_against_the_methodology():
    params = LinkFailureParams.model_validate(PRESET.params)
    assert (params.nbytes, params.inject_fraction, params.cycles) == ("250M", 0.2, 5)
    assert params.locations == ["leaf1:eth2->spine2"]


def test_the_location_exists_on_the_shipped_fabric(topology):
    assert "leaf1:eth2->spine2" in {loc.label for loc in failure_locations(topology)}


def test_eight_caps_with_unique_names_all_anchored_on_run_start():
    caps = PRESET.impairments
    assert len(caps) == 8
    assert len({c["name"] for c in caps}) == 8
    assert {(c["target"]["node"], c["target"]["interface"]) for c in caps} == LINKS
    for c in caps:
        assert c["name"] == f"cap-{c['target']['node']}-{c['target']['interface']}"
        assert c["kind"] == "clab-rate"
        assert c["params"] == {"rate": "1gbit"}
        assert c["trigger"] == {"anchor": {"kind": "run_start"}, "tolerance": 1.0}


def test_the_description_is_one_sentence():
    assert PRESET.description.count(". ") == 0 and PRESET.description.endswith(".")


def test_check_static_accepts_the_preset_on_the_shipped_fabric(tmp_path, topology):
    registry = MethodologyRegistry()
    registry.register(METHODOLOGY)
    loaded = record.build_record(
        METHODOLOGY.id,
        name="demo",
        target="link-failure-clos",
        root=tmp_path / "results",
        cwd=tmp_path,
        registry=registry,
        preset="readme-demo",
    )
    assert len(loaded.record.impairments) == 8
    runner.check_static(loaded, topology)
