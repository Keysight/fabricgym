"""Followup #13: per-run topology.json artifact + classify_links refactor.

The viz layer used to re-parse the containerlab YAML on disk to classify
host-facing vs uplink interfaces. That broke for physical-platform deploys
(no clab YAML) and for archived runs whose checkout had moved. Now the
orchestrator writes a trimmed `topology.json` sibling to `manifest.json`,
and the viz layer reads link/role data straight from that artifact via
`_load_topology_artifact` -> `_classify_links`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.prepare import (
    _classify_links,
    _load_topology_artifact,
)


def test_classify_links_separates_host_and_uplink() -> None:
    """Two-tier topology: leaf<->host links produce host_ifaces, leaf<->spine
    links produce uplink_ifaces; both endpoints of a switch-switch link get
    classified."""
    links = [
        {
            "src_node": "leaf1",
            "src_port": "Ethernet0",
            "dst_node": "host1",
            "dst_port": "eth1",
        },
        {
            "src_node": "leaf1",
            "src_port": "Ethernet48",
            "dst_node": "spine1",
            "dst_port": "Ethernet0",
        },
    ]
    roles = {"leaf1": "leaf", "spine1": "spine", "host1": "host"}

    topo_map = _classify_links(links, roles)

    assert topo_map is not None
    assert topo_map.host_ifaces == ["Ethernet0"]
    assert topo_map.uplink_ifaces == ["Ethernet0", "Ethernet48"]
    # Peer map carries both endpoints of the leaf<->spine link
    assert topo_map.peer_map[("leaf1", "Ethernet48")] == "spine1"
    assert topo_map.peer_map[("spine1", "Ethernet0")] == "leaf1"
    # Host-side endpoints aren't classified
    assert ("host1", "eth1") not in topo_map.peer_map


def test_classify_links_returns_none_when_no_switch_endpoints() -> None:
    """All-host link list shouldn't synthesize a topology map."""
    links = [
        {
            "src_node": "host1",
            "src_port": "eth1",
            "dst_node": "host2",
            "dst_port": "eth1",
        }
    ]
    assert _classify_links(links, {"host1": "host", "host2": "host"}) is None


def test_classify_links_treats_all_non_host_roles_as_switch() -> None:
    """super_spine, spine, leaf, rail must all classify the same way (uplink
    when peering with another switch role)."""
    links = [
        {
            "src_node": "leaf1",
            "src_port": "Ethernet48",
            "dst_node": "spine1",
            "dst_port": "Ethernet0",
        },
        {
            "src_node": "spine1",
            "src_port": "Ethernet48",
            "dst_node": "ss1",
            "dst_port": "Ethernet0",
        },
    ]
    roles = {"leaf1": "leaf", "spine1": "spine", "ss1": "super_spine"}
    topo_map = _classify_links(links, roles)
    assert topo_map is not None
    assert topo_map.host_ifaces == []
    assert "Ethernet48" in topo_map.uplink_ifaces


def test_load_topology_artifact_round_trip(tmp_path: Path) -> None:
    """Writing the artifact + manifest pointer that orchestrator emits and
    reading it through `_load_topology_artifact` produces a working
    `_TopologyMap`."""
    artifact = {
        "name": "clos-test",
        "platform": "containerlab",
        "nodes": [
            {
                "name": "leaf1",
                "role": "leaf",
                "tier": 1,
                "group": None,
                "control_address": "10.0.0.1",
                "nos_version": "202012",
            },
            {
                "name": "spine1",
                "role": "spine",
                "tier": 2,
                "group": None,
                "control_address": "10.0.0.2",
                "nos_version": "202012",
            },
            {
                "name": "host1",
                "role": "host",
                "tier": 0,
                "group": "g1",
                "control_address": "10.0.0.3",
                "nos_version": "",
            },
        ],
        "links": [
            {"src_node": "leaf1", "src_port": "Ethernet0", "dst_node": "host1", "dst_port": "eth1"},
            {
                "src_node": "leaf1",
                "src_port": "Ethernet48",
                "dst_node": "spine1",
                "dst_port": "Ethernet0",
            },
        ],
    }
    (tmp_path / "topology.json").write_text(json.dumps(artifact))
    manifest = {
        "topology": {
            "name": "clos-test",
            "topology_artifact": "topology.json",
        }
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))

    loader = RunDataLoader(tmp_path)
    topo_map = _load_topology_artifact(loader)

    assert topo_map is not None
    assert topo_map.host_ifaces == ["Ethernet0"]
    assert topo_map.uplink_ifaces == ["Ethernet0", "Ethernet48"]


def test_load_topology_artifact_returns_none_when_pointer_missing(tmp_path: Path) -> None:
    """A manifest with no `topology_artifact` key shouldn't crash — callers
    fall back to permissive plotting."""
    (tmp_path / "manifest.json").write_text(json.dumps({"topology": {"name": "clos-test"}}))
    loader = RunDataLoader(tmp_path)
    assert _load_topology_artifact(loader) is None


def test_load_topology_artifact_returns_none_when_file_missing(tmp_path: Path) -> None:
    """Pointer present but file absent (e.g. archive lost the sibling) is
    benign — the loader logs a warning and returns None."""
    (tmp_path / "manifest.json").write_text(
        json.dumps({"topology": {"topology_artifact": "topology.json"}})
    )
    loader = RunDataLoader(tmp_path)
    assert _load_topology_artifact(loader) is None


# ---------------------------------------------------------------------------
# is_single_tier() tests
# ---------------------------------------------------------------------------


def _write_artifact_and_manifest(
    tmp_path: Path, artifact: dict, manifest_extra: dict | None = None
) -> RunDataLoader:
    """Helper: write topology.json + manifest.json and return a loader."""
    (tmp_path / "topology.json").write_text(json.dumps(artifact))
    manifest: dict = {"topology": {"name": "test", "topology_artifact": "topology.json"}}
    if manifest_extra:
        manifest.update(manifest_extra)
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    return RunDataLoader(tmp_path)


def test_is_single_tier_returns_true_for_flat_leaf_only_topology(tmp_path: Path) -> None:
    """Flat topology with leaf-only switches (tier=1 on all) -> True."""
    artifact = {
        "name": "flat-4h",
        "platform": "containerlab",
        "nodes": [
            {"name": "leaf1", "role": "leaf", "tier": 1},
            {"name": "leaf2", "role": "leaf", "tier": 1},
            {"name": "host1", "role": "host", "tier": 0},
            {"name": "host2", "role": "host", "tier": 0},
        ],
        "links": [],
    }
    loader = _write_artifact_and_manifest(tmp_path, artifact)
    assert loader.is_single_tier() is True


def test_is_single_tier_returns_false_for_clos_topology(tmp_path: Path) -> None:
    """Clos topology with both leaf (tier=1) and spine (tier=2) switches -> False."""
    artifact = {
        "name": "clos-8h",
        "platform": "containerlab",
        "nodes": [
            {"name": "leaf1", "role": "leaf", "tier": 1},
            {"name": "leaf2", "role": "leaf", "tier": 1},
            {"name": "spine1", "role": "spine", "tier": 2},
            {"name": "spine2", "role": "spine", "tier": 2},
            {"name": "host1", "role": "host", "tier": 0},
        ],
        "links": [],
    }
    loader = _write_artifact_and_manifest(tmp_path, artifact)
    assert loader.is_single_tier() is False


def test_is_single_tier_returns_none_when_no_topology_artifact(tmp_path: Path) -> None:
    """No topology artifact pointer in manifest -> None (cannot determine)."""
    (tmp_path / "manifest.json").write_text(json.dumps({"topology": {"name": "clos-8h"}}))
    loader = RunDataLoader(tmp_path)
    assert loader.is_single_tier() is None


def test_is_single_tier_falls_back_to_roles_when_tier_absent(tmp_path: Path) -> None:
    """When tier field is absent, fall back to roles: leaf-only -> True."""
    artifact = {
        "name": "flat-no-tier",
        "platform": "containerlab",
        "nodes": [
            {"name": "leaf1", "role": "leaf"},
            {"name": "leaf2", "role": "leaf"},
            {"name": "host1", "role": "host"},
        ],
        "links": [],
    }
    loader = _write_artifact_and_manifest(tmp_path, artifact)
    assert loader.is_single_tier() is True


def test_is_single_tier_returns_false_via_roles_for_mixed_switch_types(tmp_path: Path) -> None:
    """When tier is absent but both leaf and spine roles present -> False."""
    artifact = {
        "name": "clos-no-tier",
        "platform": "containerlab",
        "nodes": [
            {"name": "leaf1", "role": "leaf"},
            {"name": "spine1", "role": "spine"},
            {"name": "host1", "role": "host"},
        ],
        "links": [],
    }
    loader = _write_artifact_and_manifest(tmp_path, artifact)
    assert loader.is_single_tier() is False


@pytest.mark.parametrize(
    ("switches", "count"),
    [
        ([("leaf1", "leaf", 0), ("leaf2", "leaf", 0)], 1),
        ([("leaf1", "leaf", 0), ("spine1", "spine", 1)], 2),
        ([("leaf1", "leaf", 0), ("spine1", "spine", 1), ("ss1", "super_spine", 2)], 3),
        # no tier values: each role stands for its tier
        ([("leaf1", "leaf", None), ("spine1", "spine", None), ("ss1", "super_spine", None)], 3),
        ([("rail1", "rail", None), ("rail2", "rail", None)], 1),
    ],
)
def test_tier_count_counts_switch_tiers(tmp_path: Path, switches, count) -> None:
    nodes = [{"name": n, "role": r, **({} if t is None else {"tier": t})} for n, r, t in switches]
    nodes.append({"name": "host1", "role": "host", "tier": -1})
    loader = _write_artifact_and_manifest(tmp_path, {"nodes": nodes, "links": []})
    assert loader.tier_count() == count
    assert loader.is_single_tier() is (count == 1)


def test_host_count_counts_host_role_nodes(tmp_path: Path) -> None:
    nodes = [
        {"name": "leaf1", "role": "leaf", "tier": 1},
        {"name": "spine1", "role": "spine", "tier": 2},
        {"name": "host1", "role": "host", "tier": 0},
        {"name": "host2", "role": "host", "tier": 0},
        {"name": "host3", "role": "host", "tier": 0},
    ]
    loader = _write_artifact_and_manifest(tmp_path, {"nodes": nodes, "links": []})
    assert loader.host_count() == 3


def test_host_count_is_zero_for_an_artifact_listing_no_hosts(tmp_path: Path) -> None:
    """An artifact that lists no host is a count, not an unknown."""
    nodes = [{"name": "leaf1", "role": "leaf", "tier": 1}]
    loader = _write_artifact_and_manifest(tmp_path, {"nodes": nodes, "links": []})
    assert loader.host_count() == 0


def test_host_count_is_none_without_a_topology_artifact(tmp_path: Path) -> None:
    """No artifact: None, which callers must surface rather than guess."""
    (tmp_path / "manifest.json").write_text(json.dumps({"topology": {"name": "clos-8h"}}))
    assert RunDataLoader(tmp_path).host_count() is None


def test_fct_samples_reads_the_runs_metrics_block() -> None:
    manifest = {"metrics": {"type": "sweep", "fct_samples": [12.0, 12.3, 12.5]}}
    assert RunDataLoader.from_manifest(manifest).fct_samples() == [12.0, 12.3, 12.5]


@pytest.mark.parametrize(
    "manifest",
    [
        pytest.param({"metrics": {"type": "sweep", "sweep_results": []}}, id="no-samples"),
        pytest.param({}, id="no-metrics"),
    ],
)
def test_fct_samples_is_empty_when_the_run_recorded_none(manifest) -> None:
    """The loader has no fallback of its own: a run-level list or nothing."""
    assert RunDataLoader.from_manifest(manifest).fct_samples() == []
