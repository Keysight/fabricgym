"""Single-file resolver contract: each spec fixture must produce a BoundTopology
semantically equal to its pinned golden, with structural invariants intact."""

from __future__ import annotations

from pathlib import Path

import pytest

from fabricgym._domain.fabric.bound import BoundTopology
from tests.fabric_paths_helpers import pinned_paths

from .conftest import GOLDEN_DIR, assert_or_update_golden, spec_bound
from .scenarios import SCENARIOS, Scenario


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.name)
def test_spec_matches_golden(scenario: Scenario, tmp_path: Path) -> None:
    assert_or_update_golden(scenario, spec_bound(scenario, tmp_path))


def test_every_golden_has_a_scenario() -> None:
    names = {s.name for s in SCENARIOS}
    stale = sorted(
        p.name
        for p in GOLDEN_DIR.glob("*.bound.yaml")
        if p.name[: -len(".bound.yaml")] not in names
    )
    assert not stale, f"goldens with no example under fabric/examples/: {stale}"


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.name)
def test_build_invariants(scenario: Scenario, tmp_path: Path) -> None:
    bound = spec_bound(scenario, tmp_path)
    assert bound.name == scenario.name
    assert bound.nodes, "built topology has no nodes"
    # A hosts-only fabric (switches FabricGym does not manage) has no links.
    hosts_only = all(n.role.value == "host" for n in bound.nodes)
    assert bound.links or hosts_only, "built topology has no links"
    for node in bound.nodes:
        assert node.profile, f"{node.name}: no profile resolved"
        assert node.kind, f"{node.name}: no kind resolved"


def test_physical_sonic_frr_propagates_gnmi(tmp_path: Path) -> None:
    scenario = next(s for s in SCENARIOS if s.name == "physical-sonic-frr")
    bound = spec_bound(scenario, tmp_path)
    leaf2 = next(n for n in bound.nodes if n.name == "leaf2")
    assert leaf2.gnmi is not None, "leaf2 gnmi block was not propagated"
    assert leaf2.gnmi.port == 8080
    assert leaf2.gnmi.credential_ref == "leaf-b-gnmi"


@pytest.mark.integration
def test_build_uses_custom_profile_from_extra_read_dir(tmp_path, monkeypatch):
    repo_fabric = Path(__file__).resolve().parents[3] / "fabric"

    extra = tmp_path / "myfab"
    (extra / "profiles").mkdir(parents=True)
    base = (repo_fabric / "profiles" / "sonic-leaf-frr.yaml").read_text()
    (extra / "profiles" / "sonic-leaf-frr-jumbo.yaml").write_text(
        base.replace("name: sonic-leaf-frr", "name: sonic-leaf-frr-jumbo")
    )

    pinned = pinned_paths(repo_fabric, extra)
    monkeypatch.setattr("fabricgym._config.fabric_paths.load_fabric_paths", lambda cwd=None: pinned)

    spec_yaml = tmp_path / "custom.yaml"
    spec_yaml.write_text(
        "fabric: custom\n"
        "topology: clos\n"
        "size: {spines: 2, leaves: 2, hosts_per_leaf: 2}\n"
        "roles:\n"
        "  leaf: {profile: sonic-leaf-frr-jumbo}\n"
    )

    from typer.testing import CliRunner

    from fabricgym._cli.fabric import fabric_app

    out = tmp_path / "custom.bound.yaml"
    result = CliRunner().invoke(fabric_app, ["build", str(spec_yaml), "--output", str(out)])
    assert result.exit_code == 0, f"{result.stdout}\n{result.exception}"
    bound = BoundTopology.load_yaml(out)
    leaf_profiles = {n.profile for n in bound.nodes if n.role.value in ("leaf", "rail")}
    assert leaf_profiles == {"sonic-leaf-frr-jumbo"}
