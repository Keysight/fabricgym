"""Tests for fabricgym._results.manager.ResultRun behavior beyond what's
covered by test_id_counter.py and test_orphan_sweep.py."""

from __future__ import annotations

import json
from pathlib import Path

from fabricgym._results.manager import ResultManager, ResultRun


def _write_manifest(run_dir: Path, manifest: dict) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "manifest.json").write_text(json.dumps(manifest))


class TestNoExperimentTagIsSynthesized:
    """The `experiment` tag is the operator's experiment name, stamped by
    `fabricgym experiment run`. A manifest that only has a top-level
    `experiment_id` (written before the rename to `run_name`) reads back
    without the tag."""

    def test_no_experiment_tag_is_synthesized(self, tmp_path: Path) -> None:
        run_dir = tmp_path / "2026-05-19T10-00-00"
        _write_manifest(run_dir, {"experiment_id": "trial-a", "tags": {"fabric": "clos"}})

        run = ResultRun(run_dir)

        assert run.get_all_tags() == {"fabric": "clos"}
        assert run.get_tag("experiment") is None
        assert run.has_tag("experiment") is False

    def test_an_experiment_tag_in_the_manifest_is_read(self, tmp_path: Path) -> None:
        run_dir = tmp_path / "2026-05-19T10-01-00"
        _write_manifest(
            run_dir,
            {"run_name": "other", "tags": {"experiment": "trial-a", "fabric": "clos"}},
        )

        run = ResultRun(run_dir)

        assert run.get_tag("experiment") == "trial-a"
        assert run.has_tag("experiment", "trial-a") is True
        assert run.has_tag("experiment", "trial-b") is False

    def test_no_manifest_returns_empty(self, tmp_path: Path) -> None:
        run_dir = tmp_path / "2026-05-19T10-03-00"
        run_dir.mkdir()
        assert ResultRun(run_dir).get_all_tags() == {}


class TestRunResultsManifestTags:
    """C1: RunResults.to_manifest must emit `experiment` under
    tags so the on-disk shape matches the read-side contract."""

    def _make_result(self, **overrides):
        from datetime import UTC, datetime, timedelta

        from fabricgym._domain.results import RunResults, WorkloadMetrics

        start = datetime.now(UTC)
        defaults = {
            "id": 1,
            "run_id": "2026-05-19T11-00-00",
            "run_name": "trial-a",
            "metrics": WorkloadMetrics(jct_seconds=1.0, throughput_gbps=10.0),
            "start_time": start,
            "end_time": start + timedelta(seconds=1),
        }
        defaults.update(overrides)
        return RunResults(**defaults)

    def test_run_without_tags_has_no_experiment_tag(self):
        manifest = self._make_result().to_manifest()

        assert "experiment" not in manifest["tags"]

    def test_an_experiment_tag_the_caller_passed_is_kept(self):
        manifest = self._make_result(tags={"experiment": "from-tags"}).to_manifest()

        assert manifest["tags"]["experiment"] == "from-tags"

    def test_manifest_has_no_top_level_experiment_id(self):
        """The experiment name lives in the `experiment` tag; the top-level
        `run_name` names the run, and `experiment_id` is gone."""
        manifest = self._make_result().to_manifest()

        assert "experiment_id" not in manifest
        assert manifest["run_name"] == "trial-a"

    def test_schema_version_bumped(self):
        from fabricgym._domain.schemas_v3 import MANIFEST_SCHEMA_VERSION

        manifest = self._make_result().to_manifest()
        assert manifest["schema_version"] == MANIFEST_SCHEMA_VERSION

    def test_telemetry_export_status_serializes_when_set(self):
        """A recorded export failure must reach the manifest.

        Previously the orchestrator caught the Prometheus-export error
        silently with a logger.warning, leaving no on-disk trace; the run
        looked successful but had no timeseries.parquet and no way to tell
        why."""
        manifest = self._make_result(
            telemetry_export_status="failed: No metrics data retrieved from Prometheus",
        ).to_manifest()

        assert (
            manifest["telemetry_export_status"]
            == "failed: No metrics data retrieved from Prometheus"
        )

    def test_telemetry_export_status_omitted_when_unset(self):
        """Runs without telemetry shouldn't carry the field at all — the
        absence is meaningful (no export was attempted)."""
        manifest = self._make_result().to_manifest()

        assert "telemetry_export_status" not in manifest


class TestCreateRunSignature:
    """C1: ResultManager.create_run no longer takes a positional
    `experiment` argument. Experiment is now a tag emitted by
    RunResults.to_manifest, not a positional carried along
    just to seed in-memory metadata that nothing else reads."""

    def test_create_run_without_experiment_positional(self, tmp_path: Path) -> None:
        from fabricgym._results import ResultManager

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        run = mgr.create_run()

        assert run.run_dir.exists()
        # Metadata still gets id/timestamps/git_sha — just no "experiment".
        assert run.metadata.get("id") == 1
        assert "experiment" not in run.metadata

    def test_create_run_with_explicit_id_does_not_increment_counter(self, tmp_path: Path) -> None:
        """When the caller (the orchestrator) has already allocated an
        ID via get_next_id(), passing it explicitly into create_run must
        skip the internal get_next_id() call — otherwise every run burns
        two IDs and the visible run-id sequence jumps by 2 each time."""
        from fabricgym._results import ResultManager

        mgr = ResultManager(results_root=tmp_path, repo_root=tmp_path)
        pre_allocated = mgr.get_next_id()  # caller does this first
        assert pre_allocated == 1

        run = mgr.create_run(id=pre_allocated)
        assert run.metadata.get("id") == pre_allocated

        # The counter must still sit at `pre_allocated`; next call should
        # advance to pre_allocated + 1, not pre_allocated + 2.
        assert mgr.get_next_id() == pre_allocated + 1


def test_run_scope_claims_a_free_directory_when_the_second_is_taken(tmp_path: Path) -> None:
    """Two runs starting in the same second must not share a directory.

    ``run_scope`` used to build the path straight from the requested id,
    bypassing the atomic claim in ``_allocate_run_dir`` — so a second run
    in the same second silently overwrote the first's manifest. Run ids
    carry second resolution, so this is reachable by any two fast runs,
    and by two concurrent ``fabricgym run`` processes.
    """
    manager = ResultManager(results_root=tmp_path)
    run_id = "2026-01-02T03-04-05"

    with manager.run_scope(run_id) as first:
        (first.run_dir / "manifest.json").write_text('{"run_id": "x"}')

    with manager.run_scope(run_id) as second:
        assert second.run_dir != first.run_dir
        assert second.run_dir.name == "2026-01-02T03-04-06"
        (second.run_dir / "manifest.json").write_text('{"run_id": "y"}')

    assert (first.run_dir / "manifest.json").read_text() == '{"run_id": "x"}'


def test_run_scope_honors_a_non_timestamp_run_id(tmp_path: Path) -> None:
    """A label that isn't a timestamp has no next second to advance to."""
    manager = ResultManager(results_root=tmp_path)

    with manager.run_scope("my-label") as scope:
        assert scope.run_dir.name == "my-label"
