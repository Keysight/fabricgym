"""Live `fabric import` round-trip against a really-deployed lab.

The offline self-consistency tests (tests/integration/fabric/) already pin
render->import; this test instead consumes the topology-data.json that the
REAL containerlab version wrote at deploy time, so a clab format change
breaks here first. Graph identity (node names+roles, link-pair multiset) is
the invariant; port numbers and profiles are not (import renumbers ports,
and routing/profile info is not recoverable from clab output).
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from fabricgym._domain.fabric.bound import BoundTopology

from .harness import BUILD_TIMEOUT, run_cli

pytestmark = pytest.mark.clab


def test_live_topology_data_reimports_to_same_graph(linux_bgp_lab, clab_sandbox):
    lab = linux_bgp_lab
    stash = lab.deployed.platform_stash["containerlab"]
    lab_dir = Path(stash["topo_file"]).parent / f"clab-{stash['lab_name']}"
    topology_data = lab_dir / "topology-data.json"
    assert topology_data.is_file(), (
        f"containerlab did not write {topology_data} — did the lab-dir layout change?"
    )

    out_dir = clab_sandbox / "artifacts" / "import"
    r = run_cli(
        ["fabric", "import", str(topology_data), "--directory", str(out_dir)],
        cwd=clab_sandbox,
        timeout=BUILD_TIMEOUT,
    )
    assert r.returncode == 0, f"fabric import failed:\n{r.stdout}\n{r.stderr}"
    spec_path = out_dir / f"{stash['lab_name']}.yaml"
    assert spec_path.is_file(), f"import did not write {spec_path}"

    imported_bound_path = out_dir / "imported-bound.yaml"
    r = run_cli(
        ["fabric", "build", str(spec_path), "--output", str(imported_bound_path)],
        cwd=clab_sandbox,
        timeout=BUILD_TIMEOUT,
    )
    assert r.returncode == 0, f"build of imported spec failed:\n{r.stdout}\n{r.stderr}"
    imported = BoundTopology.load_yaml(imported_bound_path)

    assert {(n.name, n.role) for n in imported.nodes} == {(n.name, n.role) for n in lab.bound.nodes}
    imported_pairs = Counter(frozenset({lk.src_node, lk.dst_node}) for lk in imported.links)
    original_pairs = Counter(frozenset({lk.src_node, lk.dst_node}) for lk in lab.bound.links)
    assert imported_pairs == original_pairs
