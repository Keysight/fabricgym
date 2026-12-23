"""A run's manifest records the lab file and the deploy it ran on."""

from pathlib import Path
from unittest.mock import Mock

from fabricgym._application.orchestrator import RunOrchestrator
from fabricgym._application.topology_source import topology_source
from fabricgym._config.fabric_paths import FabricPaths, Hierarchy
from fabricgym._domain.fabric.builtin import localhost_topology
from fabricgym._domain.results import WorkloadMetrics
from fabricgym._domain.run import Run
from tests.conftest import make_deployed_topology

STAMP = "2026-01-01T00:00:00Z"


def _paths(tmp_path: Path) -> tuple[FabricPaths, Path]:
    lab = tmp_path / "lab"
    paths = FabricPaths(
        library=Hierarchy(tmp_path / "ws" / "fabric", is_library=True),
        labs=(Hierarchy(lab / "fabric"),),
    )
    return paths, lab


def _execute(topology, source, traffic_workload):
    runner = Mock()
    runner.run.return_value = WorkloadMetrics(jct_seconds=1.0, throughput_gbps=1.0)
    run = Run(name="t", topology=topology, workload=traffic_workload, topology_source=source)
    return RunOrchestrator(workload_runner=runner).execute(run)


def test_manifest_records_topology_source(tmp_path, traffic_workload):
    paths, lab = _paths(tmp_path)
    topo = make_deployed_topology(num_hosts=2, name="f1")
    topo.deployed_at = STAMP
    file = lab / "fabric" / "deployed" / "f1@s1.yaml"
    file.parent.mkdir(parents=True)
    topo.save_yaml(file)

    source = topology_source(file, paths, DeployedTopologyAt(file))
    result = _execute(topo, source, traffic_workload)

    expected = {"lab_dir": str(lab), "path": "deployed/f1@s1.yaml", "deployed_at": STAMP}
    assert result.topology_info["source"] == expected
    assert result.to_manifest()["topology"]["source"] == expected


def DeployedTopologyAt(file: Path) -> str | None:
    from fabricgym._domain.fabric.deployed import DeployedTopology

    return DeployedTopology.load_yaml(file).deployed_at


def test_localhost_has_no_source(traffic_workload, monkeypatch):
    monkeypatch.setattr(type(traffic_workload), "min_endpoints_required", lambda self: 1)
    topo = localhost_topology()

    result = _execute(topo, None, traffic_workload)

    assert result.topology_info["source"] is None


def test_a_file_outside_every_lab_has_no_source(tmp_path):
    paths, _ = _paths(tmp_path)
    elsewhere = tmp_path / "elsewhere" / "deployed" / "f1@s1.yaml"

    assert topology_source(elsewhere, paths, STAMP) is None


def test_a_bound_file_that_run_deploys_gives_the_bound_path(tmp_path):
    paths, lab = _paths(tmp_path)
    bound = lab / "fabric" / "bound" / "f1.yaml"

    assert topology_source(bound, paths, STAMP) == {
        "lab_dir": str(lab),
        "path": "bound/f1.yaml",
        "deployed_at": STAMP,
    }


def test_a_library_file_names_the_workspace(tmp_path):
    paths, _ = _paths(tmp_path)
    f = tmp_path / "ws" / "fabric" / "deployed" / "f1.yaml"

    assert topology_source(f, paths, None) == {
        "lab_dir": str(tmp_path / "ws"),
        "path": "deployed/f1.yaml",
        "deployed_at": None,
    }


def test_redeploying_does_not_change_the_comparison_fingerprint(traffic_workload):
    topo = make_deployed_topology(num_hosts=2, name="f1")
    one = _execute(
        topo, {"lab_dir": "/l", "path": "deployed/a.yaml", "deployed_at": "x"}, traffic_workload
    )
    two = _execute(
        topo, {"lab_dir": "/l", "path": "deployed/a.yaml", "deployed_at": "y"}, traffic_workload
    )

    assert one.comparison_fingerprint.topology_hash == two.comparison_fingerprint.topology_hash
