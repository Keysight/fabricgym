"""Workload diagnostics render for any registered plugin with chart_specs + artifacts.

These tests register a fake WorkloadDefinition so they don't depend on the
trafficgen plugin being installed. (Formerly "Section C" of the extra report;
now the whole Workload Diagnostics report.)
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.generate import ReportRefused, generate
from fabricgym._reporting.reports.workload_diagnostics import WORKLOAD_DIAGNOSTICS
from fabricgym._reporting.resolve import StoredRun
from tests.unit.reporting.helpers import make_diagnostics_run


def _refusals(manifest: dict, run_dir: Path) -> list[str]:
    from fabricgym._reporting.resolve import check

    loader = RunDataLoader.from_manifest(manifest, run_path=run_dir)
    return check(WORKLOAD_DIAGNOSTICS, [StoredRun(loader=loader)]).refusals


def _generate(manifest: dict, run_dir: Path, out: Path) -> str:
    loader = RunDataLoader.from_manifest(manifest, run_path=run_dir)
    result = generate(WORKLOAD_DIAGNOSTICS, [StoredRun(loader=loader)], output_dir=out)
    return result.html_path.read_text()


def test_diagnostics_render_for_registered_plugin(tmp_path, fake_plugin):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    manifest = make_diagnostics_run(run_dir, workload_alias="fake")
    out = tmp_path / "out"
    out.mkdir()

    html = _generate(manifest, run_dir, out)
    assert "Fake CDF" in html
    assert "Fake Heatmap" in html


def test_diagnostics_render_for_qualified_alias(tmp_path, fake_plugin):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    manifest = make_diagnostics_run(run_dir, workload_alias="vendor.fake")
    out = tmp_path / "out"
    out.mkdir()

    assert "Fake CDF" in _generate(manifest, run_dir, out)


def test_diagnostics_absent_for_workload_without_chart_specs(tmp_path):
    """A workload with no chart specs has no diagnostics: the report does not apply."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    # traffic is in the registry but has no chart_specs (when discovered);
    # in this test the registry doesn't auto-discover, so the lookup
    # raises KeyError, which also suppresses the diagnostics.
    manifest = make_diagnostics_run(run_dir, workload_alias="traffic", with_artifacts=False)

    (reason,) = _refusals(manifest, run_dir)
    assert "No workload diagnostics available" in reason


def test_diagnostics_absent_when_artifacts_empty(tmp_path, fake_plugin):
    """A plugin with chart specs but no artifacts in this run: the report does not apply."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    manifest = make_diagnostics_run(run_dir, workload_alias="fake", with_artifacts=False)

    (reason,) = _refusals(manifest, run_dir)
    assert "No workload diagnostics available" in reason


def test_generate_invokes_plugin_discovery(tmp_path, monkeypatch):
    """Post-hoc report generation must discover entry-point plugins so the
    diagnostics render even when the caller didn't pre-warm the registry.

    Regression guard: before this was wired, the post-hoc CLI path silently
    dropped plugin diagnostics even when the plugin was installed, because it
    didn't call discover_plugins() the way `fabricgym run` does at startup.
    """
    from fabricgym._domain.workloads import registry as registry_module

    calls = []
    original = registry_module.default_registry.discover_plugins

    def spy() -> None:
        calls.append(None)
        original()

    monkeypatch.setattr(registry_module.default_registry, "discover_plugins", spy)

    manifest = {
        "schema_version": "0.4.0",
        "id": 1,
        "run_id": "test",
        "topology": {
            "name": "test-fabric",
            "type": "containerlab",
            "measured_bandwidth_gbps": 100.0,
        },
        "workload": {},
        "metrics": {"sweep_results": []},
        "tags": {},
    }
    out = tmp_path / "out"
    out.mkdir()

    run = StoredRun(loader=RunDataLoader.from_manifest(manifest))
    # This run's workload publishes nothing, so the report is refused; deciding
    # that must itself discover entry-point plugins, or an installed plugin's
    # diagnostics would be refused for want of a registry lookup.
    with pytest.raises(ReportRefused):
        generate(WORKLOAD_DIAGNOSTICS, [run], output_dir=out)

    assert calls, "generate should call discover_plugins()"
