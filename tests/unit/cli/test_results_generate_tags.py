"""`results generate --tag` selects its runs by tag, and `__in` splits its values
(docs/site/contributing/design/reporting.md#run-set)."""

from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from fabricgym import testing
from fabricgym._cli.main import app
from fabricgym._cli.results import _parse_tag_filters

pytestmark = pytest.mark.unit
runner = CliRunner()
REPORT = "fabricgym.workload_diagnostics"


def test_in_splits_its_values_and_coerces_each_like_a_single_value():
    assert _parse_tag_filters(["rackval.test__in=t1,t2", "rackval.step__in=200,250"]) == {
        "rackval.test__in": ["t1", "t2"],
        "rackval.step__in": [200, 250],
    }


def test_other_operators_keep_their_coercion():
    assert _parse_tag_filters(["hosts__gte=8", "fabric=clos", "x=true"]) == {
        "hosts__gte": 8,
        "fabric": "clos",
        "x": True,
    }


def test_a_filter_without_equals_is_refused():
    with pytest.raises(ValueError, match="expected key=value"):
        _parse_tag_filters(["rackval.test"])


@pytest.fixture
def runs_dir(tmp_path):
    base = tmp_path / "runs"
    for name, test in (
        ("2026-10-01T10-00-01", "t1"),
        ("2026-10-01T10-00-02", "t2"),
        ("2026-10-01T10-00-03", "t3"),
        # "t" is a substring of "t1,t2": a raw-string __in would wrongly match it
        ("2026-10-01T10-00-04", "t"),
    ):
        testing.finished_run(base, name, tags={"workload": "demo", "rackval.test": test})
    from fabricgym._results import ResultManager

    with patch(
        "fabricgym._results.ResultManager", lambda *a, **k: ResultManager(results_root=tmp_path)
    ):
        yield base


def _generated_runs(args):
    seen = {}

    def fake_generate(report, runs, **kwargs):
        seen["runs"] = sorted(r.loader.run_path.name for r in runs)
        raise SystemExit(0)

    with patch("fabricgym._reporting.generate.generate", fake_generate):
        result = runner.invoke(app, ["results", "generate", REPORT, *args])
    return result, seen.get("runs")


def test_generate_selects_runs_by_tag(runs_dir):
    result, runs = _generated_runs(["-t", "rackval.test__in=t1,t2"])
    assert runs == ["2026-10-01T10-00-01", "2026-10-01T10-00-02"], result.output


def test_generate_refuses_a_filter_that_matches_nothing(runs_dir):
    result, runs = _generated_runs(["-t", "rackval.test=t9"])
    assert result.exit_code == 1 and runs is None
    assert "rackval.test=t9" in result.output


def test_query_in_matches_either_value(runs_dir):
    result = runner.invoke(
        app, ["results", "query", "-t", "rackval.test__in=t1,t3"], env={"COLUMNS": "200"}
    )
    assert result.exit_code == 0, result.output
    assert "2 total" in result.output


def test_tag_selection_is_a_union_with_manifests_without_duplicates(runs_dir):
    t1 = runs_dir / "2026-10-01T10-00-01" / "manifest.json"
    t3 = runs_dir / "2026-10-01T10-00-03" / "manifest.json"
    _, runs = _generated_runs(["-m", str(t1), "-t", "rackval.test=t1"])
    assert runs == ["2026-10-01T10-00-01"]  # named twice, generated over once
    _, runs = _generated_runs(["-m", str(t3), "-t", "rackval.test=t1"])
    assert runs == ["2026-10-01T10-00-01", "2026-10-01T10-00-03"]
