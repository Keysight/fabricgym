"""A10 regression: every shipped fabric example must still allocate cleanly.

Before A10 the allocator silently `break`'d on subnet exhaustion, leaving
links with empty-string IPs. Now it raises. This test builds every example
spec under fabric/examples/ (against the site its header names, or the local
site) and allocates the result: if a shipped topology's addressing blocks ever
shrink below what the topology needs, CI fails loudly here. An example paired
with a site also builds against the local site: specs are portable across
sites, so a physical fabric can be tried on containerlab first.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.platform import AddressingConfig
from fabricgym._infrastructure.fabric.addressing import AddressAllocator
from tests.fabric_examples_helpers import (
    REPO_FABRIC,
    SITES_DIR,
    ShippedExample,
    shipped_examples,
)
from tests.fabric_paths_helpers import pin, pinned_paths

EXAMPLES = shipped_examples()

BUILDS = [pytest.param(e, id=e.name) for e in EXAMPLES] + [
    pytest.param(replace(e, site=None), id=f"{e.name}@local")
    for e in EXAMPLES
    if e.site is not None
]

_ADDRESSING = AddressingConfig(
    source="allocate",
    fabric_base="10.0.0.0/16",
    host_base="10.1.0.0/16",
    fabric_prefix=31,
    host_prefix=24,
)


def _build(example: ShippedExample, tmp_path: Path, monkeypatch) -> BoundTopology:
    from fabricgym._cli.fabric import fabric_app

    pin(monkeypatch, pinned_paths(REPO_FABRIC))
    out = tmp_path / f"{example.name}.bound.yaml"
    args = ["build", str(example.spec), "--output", str(out)]
    if example.site is not None:
        assert example.site.is_file(), f"{example.spec.name}: header names missing {example.site}"
        args += ["--site", str(example.site)]
    result = CliRunner().invoke(fabric_app, args)
    assert result.exit_code == 0, (
        f"build failed for {example.name}:\n{result.stdout}\n{result.exception}"
    )
    return BoundTopology.load_yaml(out)


@pytest.mark.unit
def test_every_example_site_is_paired_with_an_example() -> None:
    paired = {e.site for e in EXAMPLES if e.site is not None}
    orphans = sorted(p.name for p in SITES_DIR.glob("*.yaml") if p not in paired)
    assert not orphans, f"no example header names these sites with --site: {orphans}"


@pytest.mark.unit
@pytest.mark.parametrize("example", BUILDS)
class TestShippedTopologyAllocates:
    """Every shipped example must produce a complete AddressPlan."""

    def test_allocation_does_not_raise(self, example, tmp_path, monkeypatch) -> None:
        bound = _build(example, tmp_path, monkeypatch)
        # Must not raise. A10 regression: silent empty-IP break replaced
        # with a ValueError, so any under-provisioned example fails here.
        AddressAllocator(_ADDRESSING).allocate(bound)

    def test_all_links_get_ips(self, example, tmp_path, monkeypatch) -> None:
        bound = _build(example, tmp_path, monkeypatch)
        plan = AddressAllocator(_ADDRESSING).allocate(bound)

        # Every interface that appears in a link should have an IP.
        missing: list[str] = []
        for link in bound.links:
            for node_name, port in [
                (link.src_node, link.src_port),
                (link.dst_node, link.dst_port),
            ]:
                ip = plan.get_ip(node_name, port)
                if not ip:
                    missing.append(f"{node_name}:{port}")
        assert not missing, f"{example.name}: interfaces without IPs: {missing}"
