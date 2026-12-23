"""The opt-in tiers run only through their own recipes, never from a bare `pytest`.

The install tier (tests/install) runs through `just test-install` and its CI
wrapper `ci-test-install` (docs/site/contributing/testing.md#install), and the containerlab tier
(tests/clab) through `just test-clab` and its CI wrapper `ci-test-clab`
(docs/site/contributing/testing.md#clab). pytest.ini's addopts deselects both
markers, so only a recipe that passes `-m <marker>` selects one.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# A recipe header: a name at column 0, optional parameters, then ':' (not ':=').
_HEADER = re.compile(r"@?([A-Za-z_][\w-]*)(?:\s[^:]*)?:(?!=)")


def _recipes() -> dict[str, str]:
    """Every recipe in the justfile and its modules: "<file>:<name>" to header and body."""
    recipes: dict[str, str] = {}
    for path in [ROOT / "justfile", *sorted(ROOT.glob("*.just"))]:
        key = None
        for line in path.read_text().splitlines():
            if line.startswith((" ", "\t")):
                if key:
                    recipes[key] += line + "\n"
                continue
            match = _HEADER.match(line)
            key = f"{path.name}:{match.group(1)}" if match else None
            if key:
                recipes[key] = line + "\n"
    return recipes


# The recipes allowed to name each tier: the opt-in recipe and its CI wrapper.
_TIERS = {
    "install": {"justfile:test-install", "justfile:ci-test-install"},
    "clab": {"justfile:test-clab", "justfile:ci-test-clab", "justfile:test-clab-sonic"},
}
# The recipes allowed to pass `pytest -m`: each tier's own opt-in recipe.
# test-clab-sonic opts into the SONiC clab tiers, which need images no
# registry publishes (tests/clab/README.md).
_SELECTING = {"justfile:test-install", "justfile:test-clab", "justfile:test-clab-sonic"}


@pytest.mark.parametrize("tier", sorted(_TIERS))
def test_only_the_tier_recipes_name_the_tier(tier: str) -> None:
    recipes = _recipes()
    assert _TIERS[tier] <= recipes.keys()
    naming = {
        key
        for key, text in recipes.items()
        if f"tests/{tier}" in text
        or re.search(rf"\s-m\s+[\"']?{tier}\b", text)
        or re.search(rf"\btest-{tier}\b", text.split(":", 1)[1])
    }
    assert naming == _TIERS[tier]


def test_only_the_tier_recipes_pass_a_marker_expression() -> None:
    # Any other `pytest -m` would replace addopts' `-m "not install and not clab"`.
    overriding = {
        key
        for key, text in _recipes().items()
        for line in text.splitlines()
        if re.search(r"\bpytest\b.*\s-m\s", line)
    }
    assert overriding == _SELECTING


def test_each_tier_recipe_selects_its_marker() -> None:
    recipes = _recipes()
    for tier in _TIERS:
        assert re.search(rf"\bpytest\b.*\s-m\s+[\"']?{tier}\b", recipes[f"justfile:test-{tier}"])


def test_only_test_clab_sonic_runs_the_sonic_clab_tiers() -> None:
    """test-clab (and the shared-runner CI job behind ci-test-clab) must never
    deploy SONiC: its runners have neither image nor KVM."""
    recipes = _recipes()
    for marker in ("clab_sonic", "clab_sonic_vm"):
        assert re.search(rf"\bnot {marker}\b", recipes["justfile:test-clab"])
        assert re.search(rf"\b{marker}\b", recipes["justfile:test-clab-sonic"])


def _collect(*args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "FORCE_COLOR"}
    # Without tach: when a tier is unchanged against git, its plugin turns
    # "no tests collected" (5) into 0.
    return subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-qq", "--no-cov"]
        + ["-p", "no:cacheprovider", "-p", "no:tach", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.mark.parametrize("tier", sorted(_TIERS))
def test_a_bare_pytest_run_deselects_the_tier(tier: str) -> None:
    result = _collect(f"tests/{tier}")
    out = result.stdout + result.stderr
    assert result.returncode == 5, out  # no tests collected, and no collection error
    deselected = re.search(r"(\d+) deselected", out)
    assert deselected and int(deselected.group(1)) > 0, out
    assert not [line for line in out.splitlines() if line.startswith(f"tests/{tier}/")], out


@pytest.mark.parametrize("tier", sorted(_TIERS))
def test_the_tier_marker_selects_the_tier(tier: str) -> None:
    result = _collect(f"tests/{tier}", "-m", tier)
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert [line for line in out.splitlines() if line.startswith(f"tests/{tier}/")], out
