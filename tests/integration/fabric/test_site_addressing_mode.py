"""A site's `addressing.mode` is decided once, at build, and recorded in the
bound, so deploy and drift read it instead of re-resolving the platform file
(docs/site/contributing/design/addressing.md#sources)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from .conftest import resolve_via_spec
from .scenarios import SCENARIOS, Scenario


def _with_site_mode(scenario: Scenario, tmp_path: Path, mode: str) -> Scenario:
    assert scenario.site is not None
    site = yaml.safe_load(Path(scenario.site).read_text())
    site.setdefault("addressing", {})["mode"] = mode
    site_path = tmp_path / "sites" / Path(scenario.site).name
    site_path.parent.mkdir(parents=True)
    site_path.write_text(yaml.safe_dump(site, sort_keys=False))
    return Scenario(scenario.name, scenario.spec, str(site_path))


@pytest.mark.integration
@pytest.mark.parametrize("mode", ["none", "adopt"])
def test_build_records_the_site_mode(mode: str, tmp_path: Path) -> None:
    # The physical example's platform says `source: adopt`.
    base = next(s for s in SCENARIOS if s.name == "physical-sonic-frr")
    bound = resolve_via_spec(_with_site_mode(base, tmp_path, mode), tmp_path)
    assert bound.addressing_source == mode


@pytest.mark.integration
def test_build_without_a_site_mode_records_nothing(tmp_path: Path) -> None:
    base = next(s for s in SCENARIOS if s.name == "physical-sonic-frr")
    out = tmp_path / "out"
    out.mkdir()
    bound = resolve_via_spec(base, out)
    assert bound.addressing_source is None
    written = (out / f"{base.name}.spec.bound.yaml").read_text()
    assert "addressing_source" not in written
