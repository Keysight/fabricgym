"""Tests for generic plugin artifact + topology accessors on RunDataLoader."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from fabricgym._reporting.data.loaders import RunDataLoader


def _write_manifest(run_dir: Path, **overrides) -> None:
    base = {
        "topology": {"name": "clos-test", "topology_artifact": "topology.json"},
        "tags": {"workload": "trafficgen"},
    }
    base.update(overrides)
    (run_dir / "manifest.json").write_text(json.dumps(base))


def _write_topology(run_dir: Path) -> None:
    artifact = {
        "name": "clos-test",
        "nodes": [
            {"name": "switch1", "role": "leaf", "tier": 1},
            {"name": "host1", "role": "host", "tier": 0},
        ],
        "links": [
            {
                "src_node": "switch1",
                "src_port": "Ethernet64",
                "dst_node": "host1",
                "dst_port": "1.1",
            },
        ],
    }
    (run_dir / "topology.json").write_text(json.dumps(artifact))


def test_topology_links_returns_raw_link_list(tmp_path: Path) -> None:
    _write_manifest(tmp_path)
    _write_topology(tmp_path)

    links = RunDataLoader(tmp_path).topology_links()

    assert links == [
        {"src_node": "switch1", "src_port": "Ethernet64", "dst_node": "host1", "dst_port": "1.1"},
    ]


def test_topology_artifact_returns_full_dict(tmp_path: Path) -> None:
    _write_manifest(tmp_path)
    _write_topology(tmp_path)

    artifact = RunDataLoader(tmp_path).topology_artifact()

    assert artifact is not None
    assert artifact["name"] == "clos-test"
    assert len(artifact["nodes"]) == 2
    assert len(artifact["links"]) == 1


def test_topology_links_returns_empty_when_no_pointer(tmp_path: Path) -> None:
    _write_manifest(tmp_path, topology={"name": "clos-test"})
    assert RunDataLoader(tmp_path).topology_links() == []


def test_topology_links_returns_empty_when_file_missing(tmp_path: Path) -> None:
    _write_manifest(tmp_path)
    assert RunDataLoader(tmp_path).topology_links() == []


def test_topology_artifact_is_cached(tmp_path: Path) -> None:
    _write_manifest(tmp_path)
    _write_topology(tmp_path)
    loader = RunDataLoader(tmp_path)

    first = loader.topology_artifact()
    (tmp_path / "topology.json").unlink()
    second = loader.topology_artifact()

    assert first is second


def _write_kai_csv(run_dir: Path, tag: str, kind: str, rows: list[dict] | None = None) -> None:
    artifacts = run_dir / "artifacts"
    artifacts.mkdir(exist_ok=True)
    pd.DataFrame(rows or [{"col": 1}]).to_csv(artifacts / f"{tag}_{kind}.csv", index=False)


def test_plugin_artifact_paths_returns_empty_when_no_dir(tmp_path: Path) -> None:
    _write_manifest(tmp_path)
    assert RunDataLoader(tmp_path).plugin_artifact_paths("acme.trafficgen") == []


def test_plugin_artifact_paths_globs_when_no_manifest_block(tmp_path: Path) -> None:
    """Pre-Phase-2 fallback: discover by globbing."""
    _write_manifest(tmp_path)
    _write_kai_csv(tmp_path, "single", "qp")
    _write_kai_csv(tmp_path, "single", "port")

    trials = RunDataLoader(tmp_path).plugin_artifact_paths("acme.trafficgen")
    assert len(trials) == 1
    assert trials[0]["tag"] == "single"
    assert trials[0]["files"]["qp"] == "artifacts/single_qp.csv"
    assert trials[0]["files"]["port"] == "artifacts/single_port.csv"


def test_plugin_artifact_paths_globs_multiple_tags_sorted(tmp_path: Path) -> None:
    _write_manifest(tmp_path)
    _write_kai_csv(tmp_path, "size_b", "qp")
    _write_kai_csv(tmp_path, "size_a", "qp")

    trials = RunDataLoader(tmp_path).plugin_artifact_paths("acme.trafficgen")
    assert [t["tag"] for t in trials] == ["size_a", "size_b"]


def test_plugin_artifact_paths_prefers_manifest_declaration(tmp_path: Path) -> None:
    """When the plugin block is present, ignore filename globs."""
    _write_manifest(
        tmp_path,
        artifacts={
            "plugins": {
                "acme.trafficgen": {
                    "schema_version": "1.0.0",
                    "trials": [{"tag": "declared", "files": {"qp": "artifacts/declared_qp.csv"}}],
                }
            }
        },
    )
    # Also a stale glob target — should be ignored
    _write_kai_csv(tmp_path, "stale", "qp")

    trials = RunDataLoader(tmp_path).plugin_artifact_paths("acme.trafficgen")
    assert len(trials) == 1
    assert trials[0]["tag"] == "declared"
    assert trials[0]["files"]["qp"] == "artifacts/declared_qp.csv"


def test_plugin_artifact_paths_returns_empty_for_unknown_namespace(tmp_path: Path) -> None:
    """When the manifest *does* declare some other namespace, this one returns []."""
    _write_manifest(
        tmp_path,
        artifacts={"plugins": {"vendor.other": {"trials": []}}},
    )
    _write_kai_csv(tmp_path, "single", "qp")
    assert RunDataLoader(tmp_path).plugin_artifact_paths("acme.trafficgen") == []
