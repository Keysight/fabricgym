"""``rendered_reports``: where a run's rendered report files are, and what they say."""

import json
import os
from pathlib import Path

import pytest

from fabricgym.reporting import (
    Outcome,
    RenderedReport,
    Report,
    Requirement,
    RunView,
    rendered_reports,
    run_reports_dir,
)

pytestmark = pytest.mark.unit


def _html(root: Path, name: str = "r.html") -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("<html></html>")
    return path


def test_lists_run_dir_reports_before_results_root_reports(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "r1"
    _html(run_dir / "reports")
    _html(run_reports_dir(tmp_path, "r1"))
    result = rendered_reports(run_dir, tmp_path, "r1")
    assert [r.root for r in result] == [run_dir / "reports", run_reports_dir(tmp_path, "r1")]
    assert all(isinstance(r, RenderedReport) for r in result)


def test_location_says_where_each_report_was_found(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "r1"
    _html(run_dir / "reports", "own.html")
    _html(run_reports_dir(tmp_path, "r1"), "written.html")
    result = rendered_reports(run_dir, tmp_path, "r1")
    assert [(r.html.name, r.location) for r in result] == [
        ("own.html", "run"),
        ("written.html", "results"),
    ]


def test_run_reports_dir_is_under_the_results_root(tmp_path: Path) -> None:
    assert run_reports_dir(tmp_path, "r1") == tmp_path / "reports" / "r1"


def test_missing_roots_list_nothing(tmp_path: Path) -> None:
    assert rendered_reports(tmp_path / "r", tmp_path, "r") == []


def test_html_is_recursive_and_sorted(tmp_path: Path) -> None:
    root = run_reports_dir(tmp_path, "r1")
    _html(root, "b.html")
    _html(root, "a/z.html")
    result = rendered_reports(tmp_path / "none", tmp_path, "r1")
    assert [r.html for r in result] == [root / "a" / "z.html", root / "b.html"]


def test_symlink_escaping_the_root_is_skipped(tmp_path: Path) -> None:
    outside = _html(tmp_path / "outside", "secret.html")
    root = run_reports_dir(tmp_path, "r1")
    root.mkdir(parents=True)
    os.symlink(outside, root / "link.html")
    _html(root, "ok.html")
    result = rendered_reports(tmp_path / "none", tmp_path, "r1")
    assert [r.html.name for r in result] == ["ok.html"]


@pytest.mark.parametrize("text", ["{", "[1]"])
def test_bad_or_non_object_sidecar_is_empty(tmp_path: Path, text: str) -> None:
    root = run_reports_dir(tmp_path, "r1")
    _html(root, "r.html")
    (root / "r.sidecar.json").write_text(text)
    result = rendered_reports(tmp_path / "none", tmp_path, "r1")
    assert [r.sidecar for r in result] == [{}]


def test_sidecar_is_read(tmp_path: Path) -> None:
    root = run_reports_dir(tmp_path, "r1")
    _html(root, "r.html")
    (root / "r.sidecar.json").write_text(json.dumps({"title": "T", "verdict": "pass"}))
    (result,) = rendered_reports(tmp_path / "none", tmp_path, "r1")
    assert result.sidecar == {"title": "T", "verdict": "pass"}


def test_rendering_names_are_public() -> None:
    from fabricgym import reporting
    from fabricgym._reporting.render import chart_renderer

    assert reporting.render_chart is chart_renderer.render_chart


# --- ReportRegistry, applies, render_chart through the public path ---------------


def _report(report_id: str, *requires: Requirement) -> Report:
    return Report(id=report_id, title=report_id, sections=[], requires=list(requires))


def test_report_registry_registers_gets_and_lists_sorted() -> None:
    from fabricgym.reporting import ReportRegistry

    registry = ReportRegistry()
    b, a = _report("b"), _report("a")
    registry.register(b)
    registry.register(a)
    assert registry.names() == ["a", "b"]
    assert registry.get("a") is a


def test_report_registry_rejects_duplicates() -> None:
    from fabricgym._reporting.report import DuplicateReportError
    from fabricgym.reporting import ReportRegistry

    registry = ReportRegistry()
    registry.register(_report("a"))
    with pytest.raises(DuplicateReportError, match="'a'"):
        registry.register(_report("a"))


def test_report_registry_unknown_id_names_the_registered_ones() -> None:
    from fabricgym.reporting import ReportRegistry, UnknownReportError

    registry = ReportRegistry()
    registry.register(_report("a"))
    registry.register(_report("b"))
    with pytest.raises(UnknownReportError, match=r"\['a', 'b'\]"):
        registry.get("nope")


def test_applies_is_empty_for_a_satisfied_report_and_explains_a_refused_one(
    tmp_path: Path,
) -> None:
    from fabricgym.reporting import RunDataLoader, StoredRun, applies, refuse, requirement
    from fabricgym.testing import finished_run

    run = StoredRun(loader=RunDataLoader(finished_run(tmp_path, "r1")))

    @requirement("always satisfied")
    def fine(view: RunView) -> None:
        return None

    @requirement("never satisfied")
    def never(view: RunView) -> Outcome:
        return refuse("not this run")

    assert applies(_report("ok", fine), [run]) == []
    reasons = applies(_report("no", never), [run])
    assert reasons
    assert any("not this run" in reason for reason in reasons)


def test_render_chart_draws_a_line_figure() -> None:
    import pandas as pd
    import plotly.graph_objects as go

    from fabricgym.reporting import LineSpec, render_chart

    df = pd.DataFrame({"t": [1, 2, 3], "v": [1.0, 2.0, 3.0]})
    figure = render_chart(LineSpec(title="L", source_key="s", x="t", y="v"), df)
    assert isinstance(figure, go.Figure)
    assert len(figure.data) == 1


def test_render_chart_names_a_missing_column() -> None:
    import pandas as pd

    from fabricgym.reporting import ChartRenderError, LineSpec, render_chart

    df = pd.DataFrame({"t": [1, 2]})
    with pytest.raises(ChartRenderError, match="missing_col"):
        render_chart(LineSpec(title="L", source_key="s", x="t", y="missing_col"), df)


def test_palettes_are_immutable() -> None:
    from fabricgym.reporting import DARK_QUALITATIVE_PALETTE, QUALITATIVE_PALETTE

    assert isinstance(QUALITATIVE_PALETTE, tuple)
    assert isinstance(DARK_QUALITATIVE_PALETTE, tuple)


def test_report_registry_all_is_in_registration_order() -> None:
    from fabricgym.reporting import ReportRegistry

    registry = ReportRegistry()
    b, a = _report("b"), _report("a")
    registry.register(b)
    registry.register(a)
    assert registry.all() == [b, a]


def test_discover_reports_fills_and_returns_the_registry() -> None:
    from fabricgym.reporting import ReportRegistry, discover_reports, report_ids

    registry = ReportRegistry()
    assert discover_reports(registry) is registry
    assert registry.names() == report_ids(report_registry=ReportRegistry())
    assert registry.names()
    assert discover_reports(registry) is registry  # repeatable


def test_rendered_report_listing_ignores_foreign_dirs(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "r1"
    real = _html(run_reports_dir(tmp_path, "r1"), "real.html")
    _html(tmp_path / ".viewer" / "compare" / "d1")
    _html(tmp_path / "reports" / "_compare" / "d2")
    result = rendered_reports(run_dir, tmp_path, "r1")
    assert [(r.html, r.location) for r in result] == [(real, "results")]
