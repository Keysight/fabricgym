"""Authored prose in core's report definitions, guarded as data.

Every other gate on a report measures its *figures*. The sidecar digests
trace values; the discovery tests assert which charts render; the
generate tests assert that the What/Why *mechanism* emits. None of them reads a single authored word, so blanking one
`why=` string in a report definition is invisible to all of them -- the
whole-branch review demonstrated exactly that, blanking one talking
point and watching 682 tests pass.

This file closes that gap the only way a test can: by pinning what is
authored, not what it says. `EXPECTED_PROSE` is an inventory, so a
talking point that is deleted, blanked or whitespaced drops out of a set
and is named; `test_every_authored_string_is_substantive` then rejects
the stubs that survive an inventory check ("", "TODO", "x").

Neither test can tell good prose from bad -- nothing automatic can. They
assert that a chart the author gave a talking point still has one, and
that changing that is a deliberate edit to this file rather than a
silent loss.

Scoped to the reports core itself defines. A plugin's report is its own
package's to guard, and pinning an installed third party's prose here
would make this suite fail on an installation core does not control.
"""

from __future__ import annotations

import pytest

from fabricgym._methodologies.link_failure.report import REPORT as LINK_FAILURE
from fabricgym._reporting.report import Report, WorkloadSlot
from fabricgym._reporting.reports.workload_diagnostics import WORKLOAD_DIAGNOSTICS

pytestmark = pytest.mark.unit

CORE_REPORTS = (LINK_FAILURE, WORKLOAD_DIAGNOSTICS)

EXPECTED_PROSE: dict[str, dict[str, object]] = {
    "fabricgym.link_failure": {
        # No report-level standfirst; each chart states its own framing.
        "prose": False,
        "what": (
            "conditions_table",
            "jct_per_round",
            "median_slowdown",
            "slowdown_table",
            "steady_vs_cut",
        ),
        "why": (
            "conditions_table",
            "jct_per_round",
            "median_slowdown",
            "slowdown_table",
            "steady_vs_cut",
        ),
    },
    "fabricgym.workload_diagnostics": {
        # One `WorkloadSlot` and nothing else: its charts come from whichever
        # workload plugin the runs used, so there is no chart here to author
        # prose on. An entry appearing under `what`/`why` would mean this
        # report grew a section of its own.
        "prose": False,
        "what": (),
        "why": (),
    },
}
"""Which authored talking points each core report declares.

Membership only -- never the text. A reworded talking point does not touch
this file; a lost one does.
"""

MINIMUM_WORDS = 4
"""A talking point shorter than this is a placeholder, not an explanation.

Deliberately low. The point is to reject "TODO" and "n/a" surviving an
inventory that only asks whether *something* is there, not to legislate a
house style -- the shortest real talking point in `link_failure` today
is comfortably above it.
"""


def _charts(report: Report):
    """Every `(chart_id, entry)` in `report`, skipping workload slots."""
    for section in report.sections:
        if isinstance(section, WorkloadSlot):
            continue
        for chart in section.charts:
            yield chart.id, chart


def _declaring(report: Report, field: str) -> tuple[str, ...]:
    """The ids of charts whose `field` carries actual text.

    Truthiness is taken after `strip()` on purpose: `why=" "` is a lost
    talking point that a bare `if chart.why` would call present.
    """
    return tuple(
        sorted(chart_id for chart_id, chart in _charts(report) if getattr(chart, field).strip())
    )


def _assert_inventory(report: Report, field: str, expected: tuple[str, ...]) -> None:
    """Compare as sets, so the message names the charts rather than an index.

    A tuple comparison reports the first position that differs, which for a
    sorted list of thirteen ids points at the chart *after* the one that
    lost its prose. The whole value of this gate is that it says which.
    """
    declared = set(_declaring(report, field))
    lost = sorted(set(expected) - declared)
    gained = sorted(declared - set(expected))
    assert not lost and not gained, (
        f"{report.id}: the charts declaring `{field}` changed; "
        f"lost (blanked or deleted): {lost}; "
        f"gained (new prose to record here): {gained}"
    )


@pytest.mark.parametrize("report", CORE_REPORTS, ids=lambda r: r.id)
def test_every_authored_talking_point_is_still_authored(report):
    """The inventory bites: blanking one `why=` drops its chart id here."""
    expected = EXPECTED_PROSE[report.id]
    _assert_inventory(report, "what", expected["what"])
    _assert_inventory(report, "why", expected["why"])
    assert bool(report.prose.strip()) is expected["prose"]


@pytest.mark.parametrize("report", CORE_REPORTS, ids=lambda r: r.id)
def test_every_authored_string_is_substantive(report):
    """Nothing a reader sees is blank, and no talking point is a stub.

    `title`, section `title` and chart `heading` are required of every
    report, so they are checked outright rather than through the
    inventory. `what`/`why`/`prose` default to `""`, so only the ones the
    inventory says are declared are checked for substance here -- their
    presence is the other test's job.
    """
    assert report.title.strip(), f"{report.id}: report title is blank"
    for section in report.sections:
        assert section.title.strip(), f"{report.id}/{section.key}: section title is blank"
    for chart_id, chart in _charts(report):
        assert chart.heading.strip(), f"{report.id}/{chart_id}: heading is blank"
        if chart.placeholder is not None:
            assert chart.placeholder.strip(), f"{report.id}/{chart_id}: placeholder is blank"
        for field in ("what", "why"):
            text = getattr(chart, field)
            if not text.strip():
                continue
            assert len(text.split()) >= MINIMUM_WORDS, (
                f"{report.id}/{chart_id}: {field} is a stub, not an explanation: {text!r}"
            )
