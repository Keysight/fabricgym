"""Build-contract harness: invoke the real `fabricgym fabric build <spec>` on
each single-file FabricSpec in `fabric/examples/` and load the resulting
BoundTopology for golden comparison via `semantic_hash()`."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from fabricgym._domain.fabric.bound import BoundTopology
from tests.fabric_paths_helpers import pinned_paths

from .scenarios import Scenario

# Repo root: tests/integration/fabric/conftest.py -> parents[3]
_REPO_FABRIC = Path(__file__).resolve().parents[3] / "fabric"


@pytest.fixture(autouse=True)
def _pin_fabric_paths_to_repo(monkeypatch):
    """Hermetic resolution: ignore any developer labs.yaml; resolve
    shipped blobs against the in-repo ./fabric only."""
    pinned = pinned_paths(_REPO_FABRIC)
    monkeypatch.setattr("fabricgym._config.fabric_paths.load_fabric_paths", lambda cwd=None: pinned)
    # cli/fabric.py imports load_fabric_paths lazily via the module, so patching
    # the source module is sufficient; also patch the cli binding if present.
    import fabricgym._cli.fabric as cli_fabric

    if hasattr(cli_fabric, "load_fabric_paths"):
        monkeypatch.setattr(cli_fabric, "load_fabric_paths", lambda cwd=None: pinned)


GOLDEN_DIR = Path(__file__).parent / "golden"

# Memoize one spec build per scenario (build is deterministic).
_SPEC_CACHE: dict[str, BoundTopology] = {}


def golden_path(scenario: Scenario) -> Path:
    return GOLDEN_DIR / f"{scenario.name}.bound.yaml"


def resolve_via_spec(scenario: Scenario, tmp_path: Path) -> BoundTopology:
    """Build a scenario via its single-file spec through `fabric build`."""
    from fabricgym._cli.fabric import fabric_app

    out = tmp_path / f"{scenario.name}.spec.bound.yaml"
    args = ["build", scenario.spec, "--output", str(out)]
    if scenario.site is not None:
        args += ["--site", scenario.site]
    result = CliRunner().invoke(fabric_app, args)
    assert result.exit_code == 0, (
        f"spec build failed for {scenario.name}:\n{result.stdout}\n{result.exception}"
    )
    return BoundTopology.load_yaml(out)


def spec_bound(scenario: Scenario, tmp_path: Path) -> BoundTopology:
    """Return the scenario's spec-built BoundTopology, building + caching once."""
    if scenario.name not in _SPEC_CACHE:
        _SPEC_CACHE[scenario.name] = resolve_via_spec(scenario, tmp_path)
    return _SPEC_CACHE[scenario.name]


def semantic_hash(bound: BoundTopology) -> str:
    """Topological equivalence: content_hash with provenance normalized."""
    c = bound.model_copy(deep=True)
    c.name = ""
    c.binding = None
    c.credentials = None
    return c.content_hash()


def assert_or_update_golden(scenario: Scenario, bound: BoundTopology) -> None:
    """Compare a spec-built bound to its golden by semantic_hash, or (re)write
    the golden when FABRICGYM_UPDATE_GOLDEN=1."""
    gp = golden_path(scenario)
    if os.environ.get("FABRICGYM_UPDATE_GOLDEN") == "1":
        gp.parent.mkdir(parents=True, exist_ok=True)
        bound.save_yaml(gp)
        return
    assert gp.exists(), f"missing golden {gp}; regenerate with FABRICGYM_UPDATE_GOLDEN=1"
    golden = BoundTopology.load_yaml(gp)
    assert semantic_hash(bound) == semantic_hash(golden), (
        f"{scenario.name}: spec-built BoundTopology diverged from golden.\n"
        f"If intentional, regenerate with FABRICGYM_UPDATE_GOLDEN=1 and review the diff."
    )
