"""The labels `cleanup fabric` selects by, read off a real lab.

The legacy ownership rule (`lab_ownership.owns_legacy_topo_file`) relies on
containerlab writing `clab-topo-file=<absolute host path of the topology
file>` on every node container, in binary and in Docker mode alike. This tier
runs whichever mode the host has, so each run checks the mode it used.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from fabricgym._config.installation.identity import identity_of
from fabricgym._infrastructure.fabric.lab_ownership import owns_legacy_topo_file

from .harness import run_cli

pytestmark = pytest.mark.clab


def _labels(container: str) -> dict[str, str]:
    r = subprocess.run(
        ["docker", "inspect", "-f", "{{json .Config.Labels}}", container],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode == 0, f"{container}: docker inspect failed: {r.stderr}"
    labels: dict[str, str] = json.loads(r.stdout)
    return labels


def test_containerlab_labels_each_node_with_the_host_path_of_its_topology_file(
    linux_static_lab,
):
    lab = linux_static_lab
    bootstrap = lab.sandbox / ".fabricgym"
    topo = lab.deployed.platform_stash["containerlab"]["topo_file"]
    for node in lab.deployed.nodes:
        labels = _labels(lab.container(node.name))
        assert labels.get("containerlab") == lab.deployed.name, labels
        recorded = labels.get("clab-topo-file")
        assert recorded, f"{node.name}: no clab-topo-file label: {labels}"
        assert os.path.realpath(recorded) == os.path.realpath(topo)
        assert Path(os.path.realpath(recorded)).is_relative_to((bootstrap / "tmp").resolve())
        assert owns_legacy_topo_file(identity_of(bootstrap), recorded)


def test_every_node_carries_this_installations_labels(linux_static_lab):
    lab = linux_static_lab
    ident = identity_of(lab.sandbox / ".fabricgym")
    for node in lab.deployed.nodes:
        labels = _labels(lab.container(node.name))
        for key, value in ident.labels().items():
            if key == "fabricgym.user":
                continue  # the CLI subprocess's login name; the same user, spelled by getpass
            assert labels.get(key) == value, f"{node.name}: {key}={labels.get(key)!r}"


def test_plan_without_topology_lists_the_lab_as_this_installations(linux_static_lab):
    lab = linux_static_lab
    r = run_cli(["cleanup", "fabric", "--plan"], cwd=lab.sandbox, timeout=120)
    assert r.returncode == 0, r.stderr
    payload = json.loads(r.stdout)
    [entry] = [e for e in payload["labs"] if e["lab"] == lab.deployed.name]
    assert entry["ownership"] == "label"
    assert set(entry["containers"]) == {lab.container(n.name) for n in lab.deployed.nodes}
    assert entry["steps"][0]["action"] == "remove-lab"
    assert lab.deployed.name not in {f["lab"] for f in payload["not_ours"]}
