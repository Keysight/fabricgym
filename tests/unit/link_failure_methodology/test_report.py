"""The ``fabricgym.link_failure`` report: its two sources, its conditions source and its page."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from fabricgym import reporting, testing
from fabricgym._cli.main import app
from fabricgym._methodologies.link_failure.definition import METHODOLOGY
from fabricgym._methodologies.link_failure.report import (
    CONDITIONS_SOURCE,
    ITERATIONS_SOURCE,
    NO_CONDITIONS,
    REPORT,
    SUMMARY_SOURCE,
)

pytestmark = pytest.mark.unit

STEADY_PER_CYCLE = 2
NO_SUMMARY = "No summary: the run ended before its last cycle."


def _iteration(location: str, cycle: int, index: int, jct: float) -> dict:
    fault = index == STEADY_PER_CYCLE
    return {
        "location": location,
        "cycle": cycle,
        "index": index,
        "is_fault": fault,
        "jct_s": jct,
        "stall_s": 0.2 if fault else 0.0,
        "retransmits": 4141,
        "inject_delay_s": 3.1 if fault else None,
        "t_inject_ns": None,
        "t_restore_ns": None,
        "down_s": None,
        "cycle_steady_median_s": 8.3 if fault else None,
    }


def _summary(location: str, ratio: float) -> dict:
    return {
        "location": location,
        "steady_n": 4,
        "steady_p50_s": 8.33,
        "steady_p99_s": 8.38,
        "fault_n": 2,
        "fault_jct_median_s": 8.33 * ratio,
        "fault_jct_max_s": 8.4,
        "zero_impact_fraction": 1.0,
        "stall_median_s": 0.2,
        "stall_max_s": 0.21,
        "retransmits_median": 32088,
        "steady_retransmits_median": 21822.0,
        "excess_retransmits_median": 10266.0,
        "jct_vs_cycle_steady_median": ratio,
        "jct_vs_cycle_steady_max": ratio + 0.01,
    }


CUT = {
    "name": "fail",
    "kind": "clab-link",
    "target": {"node": "leaf1", "interface": "eth1"},
    "params": {},
    "trigger": None,
}
CAP = {
    "name": "cap",
    "kind": "clab-rate",
    "target": {"node": "leaf2", "interface": "eth2"},
    "params": {"rate": "1gbit"},
    "trigger": None,
}


def link_failure_run(
    base: Path,
    run_id: str,
    location: str,
    ratio: float = 1.5,
    *,
    summary: bool = True,
    declarations: list[dict] | None = None,
) -> reporting.StoredRun:
    run_dir = testing.finished_run(
        base,
        run_id,
        tags={
            "fabric": "link",
            "failure_location": location,
            "link_failure.location": location.replace(":", "-").replace("->", "-"),
            "fabricgym.methodology": "fabricgym.link_failure",
        },
    )
    manifest = json.loads((run_dir / "manifest.json").read_text())
    manifest["workload"] = {"cycles": 2, "steady_per_cycle": STEADY_PER_CYCLE, "nbytes": "250M"}
    (run_dir / "manifest.json").write_text(json.dumps(manifest))
    artifacts = run_dir / "artifacts"
    artifacts.mkdir()
    n = 0
    for cycle in range(2):
        for index in range(STEADY_PER_CYCLE + 1):
            jct = 8.3 * ratio if index == STEADY_PER_CYCLE else 8.3
            payload = _iteration(location, cycle, index, jct)
            (artifacts / f"iteration-{n}.json").write_text(json.dumps(payload))
            n += 1
    if summary:
        (artifacts / "summary.json").write_text(json.dumps(_summary(location, ratio)))
    declared = [CUT, CAP] if declarations is None else declarations
    (run_dir / "impairments.json").write_text(json.dumps({"declarations": declared, "firings": []}))
    return reporting.StoredRun.from_dir(run_dir)


def test_iterations_source_numbers_rounds_across_cycles(tmp_path):
    run = link_failure_run(tmp_path, "a", "leaf1:eth1->spine1")
    frame = ITERATIONS_SOURCE.builder(run.loader)
    assert list(frame["iteration"]) == [0, 1, 2, 3, 4, 5]
    assert list(frame["phase"]) == ["steady", "steady", "cable cut"] * 2
    assert set(frame["location"]) == {"leaf1:eth1->spine1"}
    assert {"cycle", "index", "jct_s", "stall_s", "retransmits"} <= set(frame.columns)


def test_summary_source_is_one_row_per_run(tmp_path):
    run = link_failure_run(tmp_path, "a", "leaf1:eth1->spine1", 1.49)
    frame = SUMMARY_SOURCE.builder(run.loader)
    assert len(frame) == 1
    assert frame["jct_vs_cycle_steady_median"].iloc[0] == 1.49


def test_a_run_without_a_summary_has_no_summary_table(tmp_path):
    run = link_failure_run(tmp_path, "a", "leaf1:eth1->spine1", summary=False)
    assert SUMMARY_SOURCE.builder(run.loader) is None


def _table_rows(html: str, title: str) -> list[list[str]]:
    """The body rows of the table titled ``title``, as cell text."""
    start = html.index(title)
    table = html[start : html.index("</table>", start)]
    body = table[table.index("</tr>") + len("</tr>") :]
    return [
        [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S)
    ]


def _two_runs(tmp_path):
    return [
        link_failure_run(tmp_path, "a", "leaf1:eth1->spine1", 1.49),
        link_failure_run(tmp_path, "b", "leaf2:eth2->spine2", 1.83),
    ]


def test_generate_over_two_runs_renders_without_a_verdict(tmp_path):
    result = reporting.generate(REPORT, _two_runs(tmp_path), output_dir=tmp_path / "out")
    assert result.verdict == "no_criteria"
    rows = _table_rows(result.html_path.read_text(), "Slowdown per failure location")
    by_location = {r[0].replace("&gt;", ">"): r for r in rows}
    assert by_location["leaf1:eth1->spine1"][3] == "1.49"
    assert by_location["leaf2:eth2->spine2"][3] == "1.83"
    assert len(rows) == 2


def test_the_median_slowdown_is_the_median_of_the_locations(tmp_path):
    runs = _two_runs(tmp_path) + [link_failure_run(tmp_path, "c", "leaf1:eth2->spine2", 1.60)]
    result = reporting.generate(REPORT, runs, output_dir=tmp_path / "out")
    (row,) = _table_rows(result.html_path.read_text(), "Median slowdown across locations")
    assert row == ["3", "1.60"]


def test_the_page_charts_steady_against_cable_cut(tmp_path):
    result = reporting.generate(REPORT, _two_runs(tmp_path), output_dir=tmp_path / "out")
    html = result.html_path.read_text()
    assert "Steady vs cable cut" in html
    assert "steady_p50_s" in html and "fault_jct_median_s" in html


def test_conditions_list_the_cut_and_the_background_cap(tmp_path):
    run = link_failure_run(tmp_path, "a", "leaf1:eth1->spine1")
    frame = CONDITIONS_SOURCE.builder(run.loader)
    assert list(frame["name"]) == ["fail", "cap"]
    assert list(frame["kind"]) == ["clab-link", "clab-rate"]
    assert list(frame["target"]) == ["node=leaf1, interface=eth1", "node=leaf2, interface=eth2"]
    assert json.loads(frame["params"].iloc[1]) == {"rate": "1gbit"}


def test_a_run_declaring_nothing_shows_the_conditions_placeholder(tmp_path):
    run = link_failure_run(tmp_path, "a", "leaf1:eth1->spine1", declarations=[])
    assert CONDITIONS_SOURCE.builder(run.loader) is None
    result = reporting.check(REPORT, [run])
    assert [e.message for e in result.unmet] == [NO_CONDITIONS]


def test_a_run_of_another_methodology_is_refused(tmp_path):
    other = reporting.StoredRun.from_dir(
        testing.finished_run(tmp_path, "x", tags={"workload": "demo"})
    )
    result = reporting.check(REPORT, [other])
    (refusal,) = result.refusals
    assert "tags.fabricgym.methodology is None" in refusal
    assert "fabricgym.link_failure methodology" in refusal


def test_a_run_without_a_summary_degrades_only_the_slowdown_table(tmp_path):
    runs = [
        link_failure_run(tmp_path, "a", "leaf1:eth1->spine1"),
        link_failure_run(tmp_path, "b", "leaf2:eth2->spine2", summary=False),
    ]
    result = reporting.check(REPORT, runs)
    assert result.refusals == []
    assert {e.message for e in result.unmet} == {NO_SUMMARY}
    only_b = reporting.check(REPORT, runs[1:])
    assert {e.message for e in only_b.unmet} == {NO_SUMMARY}
    # Only the charts that read the summary degrade; the rounds and conditions do not.
    assert {e.key for e in only_b.unmet} == {"slowdown_table", "median_slowdown", "steady_vs_cut"}


def test_the_methodology_names_a_registered_report():
    assert METHODOLOGY.report == REPORT.id


def test_explain_lists_the_three_sections():
    result = CliRunner().invoke(app, ["results", "explain", "fabricgym.link_failure"])
    assert result.exit_code == 0, result.output
    for title in ("Slowdown", "Every round", "Conditions"):
        assert title in result.output
