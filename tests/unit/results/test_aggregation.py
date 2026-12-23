"""Tests for fabricgym._results.aggregation.RunAggregator's baseline deltas."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fabricgym._results.aggregation import RunAggregator
from fabricgym._results.manager import ResultManager, ResultRun


def _run(root: Path, name: str, throughput: float) -> ResultRun:
    run_dir = root / name
    run_dir.mkdir(parents=True)
    (run_dir / "manifest.json").write_text(json.dumps({"metrics": {"throughput": throughput}}))
    return ResultRun(run_dir)


class TestBaselineDeltas:
    """The deltas are measured against the member the caller names as the
    baseline — two runs at 100 and 110 have a mean of 105, which is +5 (+5%)
    over the first and -5 (-4.545...%) under the second."""

    @pytest.fixture
    def aggregator_and_runs(self, tmp_path: Path) -> tuple[RunAggregator, list[ResultRun]]:
        aggregator = RunAggregator(ResultManager(results_root=tmp_path, repo_root=tmp_path))
        runs = [_run(tmp_path, "run-a", 100.0), _run(tmp_path, "run-b", 110.0)]
        return aggregator, runs

    def test_deltas_against_the_first_run(self, aggregator_and_runs) -> None:
        aggregator, runs = aggregator_and_runs
        stats = aggregator.aggregate_runs(runs, baseline_index=0)["metrics"]["throughput"]
        assert stats["baseline_delta_abs"] == pytest.approx(5.0)
        assert stats["baseline_delta_pct"] == pytest.approx(5.0)

    def test_deltas_against_the_second_run(self, aggregator_and_runs) -> None:
        aggregator, runs = aggregator_and_runs
        stats = aggregator.aggregate_runs(runs, baseline_index=1)["metrics"]["throughput"]
        assert stats["baseline_delta_abs"] == pytest.approx(-5.0)
        assert stats["baseline_delta_pct"] == pytest.approx(-4.545454545)

    def test_an_out_of_range_baseline_adds_no_deltas(self, aggregator_and_runs) -> None:
        aggregator, runs = aggregator_and_runs
        result = aggregator.aggregate_runs(runs, baseline_index=5)
        assert result["baseline_index"] is None
        assert "baseline_delta_abs" not in result["metrics"]["throughput"]
