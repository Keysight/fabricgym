"""A slot expands from the run's workload and keeps per-trial rendering."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

STAND_IN_CHART_TITLE = "Fixture per-QP retransmissions"
"""Matches ``conftest.STAND_IN_CHART_TITLE`` -- the stand-in workload's own
chart title, not any installed plugin's (see that constant's docstring)."""


def test_slot_expands_to_the_installed_provider_charts(plugin_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from fabricgym._reporting.reports.workload_diagnostics import WORKLOAD_DIAGNOSTICS

    res = generate(WORKLOAD_DIAGNOSTICS, [plugin_run], output_dir=tmp_path)
    html = res.html_path.read_text()
    assert STAND_IN_CHART_TITLE in html


def test_slot_renders_one_figure_per_trial(two_trial_plugin_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from fabricgym._reporting.reports.workload_diagnostics import WORKLOAD_DIAGNOSTICS

    res = generate(WORKLOAD_DIAGNOSTICS, [two_trial_plugin_run], output_dir=tmp_path)
    html = res.html_path.read_text()

    # One figure per (trial, plugin chart): one heading per trial (a CDF's
    # own layout also embeds its title in the figure's JSON, which is why
    # this counts the `<h4>` heading specifically rather than the bare
    # title text), and each trial's div id is suffixed by the spec's
    # position and its own trial tag (see
    # `_common.build_plugin_diagnostic_figs`).
    assert html.count(f"<h4>clos-8h: {STAND_IN_CHART_TITLE}</h4>") == 2
    assert 'id="plot-plugin_standin.diagnostics_cdf_0_trial1"' in html
    assert 'id="plot-plugin_standin.diagnostics_cdf_0_trial2"' in html


def test_the_report_does_not_apply_when_no_provider_contributes(iperf_run):
    # A run whose workload publishes no diagnostics would render only the slot's
    # placeholder; a viewer lists such a report as not applying instead.
    from fabricgym._reporting.reports.workload_diagnostics import WORKLOAD_DIAGNOSTICS
    from fabricgym._reporting.resolve import check

    refusals = check(WORKLOAD_DIAGNOSTICS, [iperf_run]).refusals
    assert len(refusals) == 1
    assert "registers chart specs and ships per-trial artifacts" in refusals[0]


def test_the_report_applies_when_any_run_has_diagnostics(plugin_run, iperf_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from fabricgym._reporting.reports.workload_diagnostics import WORKLOAD_DIAGNOSTICS
    from fabricgym._reporting.resolve import check

    assert check(WORKLOAD_DIAGNOSTICS, [plugin_run, iperf_run]).refusals == []
    assert generate(
        WORKLOAD_DIAGNOSTICS, [plugin_run, iperf_run], output_dir=tmp_path
    ).html_path.exists()


def test_slot_contributes_no_derived_requirements():
    """The slot derives no requirements (the real report's one requirement is
    declared, not derived) -- and, so that this cannot be
    true merely because a ``WorkloadSlot`` has nowhere to put one
    (it has no ``requires`` or ``charts`` field), pairing a slot with a
    ``Section`` that is known to derive requirements leaves those
    requirements exactly as they were without the slot.
    """
    from fabricgym._reporting.report import Report, Section, WorkloadSlot
    from fabricgym._reporting.reports.workload_diagnostics import WORKLOAD_DIAGNOSTICS
    from tests.unit.reporting.fixtures_reports import bandwidth_chart

    # its one requirement is whether the runs' workload publishes diagnostics at all
    assert [r.statement for r in WORKLOAD_DIAGNOSTICS.requirements()] == [
        "a run's workload publishes diagnostic charts and ships their artifacts"
    ]

    # `Requirement.check` is a fresh closure every time `derive_requirements`
    # runs, so two separate `.requirements()` calls never compare equal by
    # `==` even over the same chart -- comparing `statement`s (plain,
    # deterministic strings) is what the rest of this test module does for
    # the same reason (see `test_report_types.py`).
    section = Section(key="perf", title="S", per_fabric=False, charts=[bandwidth_chart()])
    without_slot = Report(id="test.without-slot", title="T", sections=[section])
    with_slot = Report(
        id="test.with-slot",
        title="T",
        sections=[section, WorkloadSlot(key="diag", title="Workload Diagnostics")],
    )
    without_slot_statements = [q.statement for q in without_slot.requirements()]
    with_slot_statements = [q.statement for q in with_slot.requirements()]
    assert with_slot_statements != []
    assert with_slot_statements == without_slot_statements
