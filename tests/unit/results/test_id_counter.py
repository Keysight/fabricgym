"""
Tests for stable ID counter functionality in ResultManager.

Tests scenarios:
- Creating runs with incrementing IDs
- Deleting latest run (ID should not reuse)
- Deleting prior run (ID should not reuse)
- Protecting runs (should display as P#)
- Deleting all runs (counter should reset)
- Deleting all-but-protected (counter should NOT reset)
"""

from datetime import UTC, datetime, timedelta

import pytest

from fabricgym._domain.results import RunResults, WorkloadMetrics
from fabricgym._results import ResultManager
from fabricgym._results.protection import ProtectionManager


@pytest.fixture
def temp_manager(tmp_path):
    """Create temporary ResultManager."""
    return ResultManager(results_root=tmp_path, repo_root=tmp_path)


@pytest.fixture
def sample_metrics():
    """Create sample WorkloadMetrics."""
    return WorkloadMetrics(jct_seconds=10.0, throughput_gbps=50.0)


def create_test_result(id: int, run_id: str, run_name: str = "trial-a", metrics=None):
    """Helper to create test RunResults."""
    if metrics is None:
        metrics = WorkloadMetrics(jct_seconds=10.0, throughput_gbps=50.0)

    return RunResults(
        id=id,
        run_id=run_id,
        run_name=run_name,
        metrics=metrics,
        start_time=datetime.now(UTC),
        end_time=datetime.now(UTC) + timedelta(seconds=10),
    )


def save_with_allocator(storage, manager, run_id, run_name="trial-a", metrics=None):
    """Mirror the production flow: orchestrator pre-allocates an ID via
    `manager.get_next_id()`, then `storage.save` uses it. Storage no
    longer allocates internally, so tests that want the counter to
    advance per save must call the allocator themselves."""
    next_id = manager.get_next_id()
    storage.save(create_test_result(next_id, run_id, run_name, metrics))


class TestIDCounter:
    """Tests for ID counter functionality."""

    def test_first_id_is_one(self, temp_manager):
        """Test that first run gets ID = 1."""
        next_id = temp_manager.get_next_id()
        assert next_id == 1

    def test_ids_increment_sequentially(self, temp_manager):
        """Test that IDs increment: 1, 2, 3..."""
        id1 = temp_manager.get_next_id()
        id2 = temp_manager.get_next_id()
        id3 = temp_manager.get_next_id()

        assert id1 == 1
        assert id2 == 2
        assert id3 == 3

    def test_counter_persists_across_instances(self, tmp_path):
        """Test that counter file persists across manager instances."""
        runs_dir = tmp_path / "runs"

        # First manager
        manager1 = ResultManager(results_root=tmp_path)
        id1 = manager1.get_next_id()
        assert id1 == 1

        # Second manager (different instance)
        manager2 = ResultManager(results_root=tmp_path)
        id2 = manager2.get_next_id()
        assert id2 == 2  # Should continue from 1

    def test_deleting_latest_run_does_not_reuse_id(
        self, temp_manager, sample_metrics, auto_increment_timestamps
    ):
        """Test that deleting latest run doesn't cause ID reuse."""
        from fabricgym._infrastructure.storage.filesystem import FileSystemRepository

        storage = FileSystemRepository(temp_manager.results_root)

        # Create 3 runs (allocator-then-save, matching the orchestrator's
        # production flow now that storage doesn't self-allocate).
        save_with_allocator(storage, temp_manager, "run1", "trial-a", sample_metrics)
        save_with_allocator(storage, temp_manager, "run2", "trial-a", sample_metrics)
        save_with_allocator(storage, temp_manager, "run3", "trial-a", sample_metrics)

        # Verify we have 3 runs
        runs = temp_manager.list_runs()
        assert len(runs) == 3

        # Delete latest run (newest by timestamp)
        latest = temp_manager.get_latest_run()
        temp_manager.delete_run(latest)

        # Verify 2 runs remain
        runs = temp_manager.list_runs()
        assert len(runs) == 2

        # Next ID should be 4, not 3
        next_id = temp_manager.get_next_id()
        assert next_id == 4

    def test_deleting_prior_run_does_not_reuse_id(
        self, temp_manager, sample_metrics, auto_increment_timestamps
    ):
        """Test that deleting a prior run doesn't cause ID reuse."""
        from fabricgym._infrastructure.storage.filesystem import FileSystemRepository

        storage = FileSystemRepository(temp_manager.results_root)

        save_with_allocator(storage, temp_manager, "run1", "trial-a", sample_metrics)
        save_with_allocator(storage, temp_manager, "run2", "trial-a", sample_metrics)
        save_with_allocator(storage, temp_manager, "run3", "trial-a", sample_metrics)

        # Get all runs and delete the middle one (by timestamp)
        runs = temp_manager.list_runs()
        runs_sorted = sorted(runs, key=lambda r: r.run_dir.name)
        middle_run = runs_sorted[1]
        temp_manager.delete_run(middle_run)

        # Verify 2 runs remain
        runs = temp_manager.list_runs()
        assert len(runs) == 2

        # Next ID should be 4, not 2
        next_id = temp_manager.get_next_id()
        assert next_id == 4

    def test_delete_all_resets_counter(
        self, temp_manager, sample_metrics, auto_increment_timestamps
    ):
        """Test that deleting all runs resets the counter."""
        from fabricgym._infrastructure.storage.filesystem import FileSystemRepository

        storage = FileSystemRepository(temp_manager.results_root)

        save_with_allocator(storage, temp_manager, "run1", "trial-a", sample_metrics)
        save_with_allocator(storage, temp_manager, "run2", "trial-a", sample_metrics)

        # Verify runs exist
        runs = temp_manager.list_runs()
        assert len(runs) == 2

        # Delete all runs (ignore_protection=True)
        count, skipped = temp_manager.delete_all_runs(ignore_protection=True)
        assert count == 2
        assert len(skipped) == 0

        # Reset counter
        temp_manager.reset_id_counter()

        # Next ID should be 1 again
        next_id = temp_manager.get_next_id()
        assert next_id == 1

    def test_delete_all_but_protected_does_not_reset(
        self, temp_manager, sample_metrics, auto_increment_timestamps
    ):
        """Test that delete_all with protected runs doesn't reset counter."""
        from fabricgym._infrastructure.storage.filesystem import FileSystemRepository

        storage = FileSystemRepository(temp_manager.results_root)
        protection_mgr = ProtectionManager(temp_manager)

        save_with_allocator(storage, temp_manager, "run1", "trial-a", sample_metrics)
        save_with_allocator(storage, temp_manager, "run2", "trial-a", sample_metrics)
        save_with_allocator(storage, temp_manager, "run3", "trial-a", sample_metrics)

        # Protect middle run
        runs = temp_manager.list_runs()
        runs_sorted = sorted(runs, key=lambda r: r.run_dir.name)
        middle_run = runs_sorted[1]
        protection_mgr.protect_run(middle_run, reason="baseline")

        # Delete all (respecting protection)
        count, skipped = temp_manager.delete_all_runs(ignore_protection=False)
        assert count == 2  # Deleted 2 runs
        assert len(skipped) == 1  # 1 protected run skipped

        # Counter should NOT be reset (protected run still exists)
        # Next ID should be 4
        next_id = temp_manager.get_next_id()
        assert next_id == 4

    def test_protected_run_keeps_its_id(self, temp_manager, sample_metrics):
        """Test that protecting a run doesn't change its ID."""
        from fabricgym._infrastructure.storage.filesystem import FileSystemRepository

        storage = FileSystemRepository(temp_manager.results_root)
        protection_mgr = ProtectionManager(temp_manager)

        save_with_allocator(storage, temp_manager, "run1", "trial-a", sample_metrics)

        # Get the run (by experiment)
        run = temp_manager.get_latest_run()
        run.load_metadata()
        original_id = run.metadata.get("id")
        assert original_id == 1

        # Protect the run
        protection_mgr.protect_run(run, reason="important baseline")

        # Reload and verify ID unchanged
        run_reloaded = temp_manager.get_latest_run()
        run_reloaded.load_metadata()
        assert run_reloaded.metadata.get("id") == original_id

    def test_counter_file_location(self, tmp_path):
        """Test that counter file is created in correct location."""
        runs_dir = tmp_path / "runs"
        manager = ResultManager(results_root=tmp_path)

        # Get first ID
        manager.get_next_id()

        # Verify counter file exists
        counter_file = runs_dir / ".id_counter"
        assert counter_file.exists()
        assert counter_file.read_text().strip() == "1"

    def test_counter_file_increments_correctly(self, tmp_path):
        """Test that counter file content increments properly."""
        runs_dir = tmp_path / "runs"
        manager = ResultManager(results_root=tmp_path)
        counter_file = runs_dir / ".id_counter"

        # Get IDs and check file
        manager.get_next_id()
        assert counter_file.read_text().strip() == "1"

        manager.get_next_id()
        assert counter_file.read_text().strip() == "2"

        manager.get_next_id()
        assert counter_file.read_text().strip() == "3"

    def test_reset_counter_removes_file(self, tmp_path):
        """Test that reset_id_counter removes the counter file."""
        runs_dir = tmp_path / "runs"
        manager = ResultManager(results_root=tmp_path)
        counter_file = runs_dir / ".id_counter"

        # Create counter
        manager.get_next_id()
        assert counter_file.exists()

        # Reset
        manager.reset_id_counter()
        assert not counter_file.exists()

        # Next ID should be 1 again
        next_id = manager.get_next_id()
        assert next_id == 1

    def test_corrupt_counter_file_recovers(self, tmp_path):
        """Test recovery from corrupted counter file."""
        runs_dir = tmp_path / "runs"
        manager = ResultManager(results_root=tmp_path)
        counter_file = runs_dir / ".id_counter"

        # Create corrupt counter
        runs_dir.mkdir(parents=True, exist_ok=True)
        counter_file.write_text("not a number")

        # Should handle gracefully and start from 1
        next_id = manager.get_next_id()
        assert next_id == 1

    def test_multiple_experiments_share_counter(self, temp_manager, sample_metrics):
        """Test that all experiments share the same ID counter."""
        from fabricgym._infrastructure.storage.filesystem import FileSystemRepository

        storage = FileSystemRepository(temp_manager.results_root)

        save_with_allocator(storage, temp_manager, "2025-01-01T10-00-00", "trial-a", sample_metrics)
        save_with_allocator(storage, temp_manager, "2025-01-01T10-01-00", "trial-b", sample_metrics)
        save_with_allocator(storage, temp_manager, "2025-01-01T10-02-00", "trial-a", sample_metrics)

        # Next ID should be 4 (shared across experiments)
        next_id = temp_manager.get_next_id()
        assert next_id == 4

    def test_ids_in_manifest_match_counter(
        self, temp_manager, sample_metrics, auto_increment_timestamps
    ):
        """Test that IDs stored in manifest match counter expectations."""
        import json

        from fabricgym._infrastructure.storage.filesystem import FileSystemRepository

        storage = FileSystemRepository(temp_manager.results_root)

        # Create runs
        result1 = create_test_result(1, "run1", "trial-a", sample_metrics)
        result2 = create_test_result(2, "run2", "trial-a", sample_metrics)

        path1 = storage.save(result1)
        path2 = storage.save(result2)

        # Verify IDs in manifest files
        manifest1 = json.loads((path1 / "manifest.json").read_text())
        manifest2 = json.loads((path2 / "manifest.json").read_text())

        assert manifest1["id"] == 1
        assert manifest2["id"] == 2


class TestProtectedRunIDs:
    """Tests for protected run ID display (P#)."""

    def test_protected_run_has_numeric_id_in_manifest(self, temp_manager, sample_metrics):
        """Test that protected runs still have numeric ID in manifest."""
        import json

        from fabricgym._infrastructure.storage.filesystem import FileSystemRepository

        storage = FileSystemRepository(temp_manager.results_root)
        protection_mgr = ProtectionManager(temp_manager)

        # Create and protect a run (will get ID 1)
        result = create_test_result(1, "run1", "trial-a", sample_metrics)
        path = storage.save(result)

        run = temp_manager.get_latest_run()
        protection_mgr.protect_run(run, reason="baseline")

        # Verify manifest still has numeric ID
        manifest = json.loads((path / "manifest.json").read_text())
        assert manifest["id"] == 1
        assert isinstance(manifest["id"], int)

    def test_list_shows_protected_as_p_prefix(self, temp_manager, sample_metrics):
        """Test that results list displays protected runs with P# prefix."""
        # This will be tested via CLI integration tests
        # The logic is in fabricgym/_cli/results.py:results_list()
        pass

    def test_show_displays_protected_with_p_prefix(self, temp_manager, sample_metrics):
        """Test that results show displays protected runs with P# prefix."""
        # This will be tested via CLI integration tests
        # The logic is in fabricgym/_cli/results.py:results_show()
        pass


class TestDeleteScenarios:
    """Tests for various deletion scenarios and ID behavior."""

    def test_delete_latest_leaves_gap(
        self, temp_manager, sample_metrics, auto_increment_timestamps
    ):
        """Test deleting latest run creates gap but doesn't reuse ID."""
        from fabricgym._infrastructure.storage.filesystem import FileSystemRepository

        storage = FileSystemRepository(temp_manager.results_root)

        save_with_allocator(storage, temp_manager, "run1", "trial-a", sample_metrics)
        save_with_allocator(storage, temp_manager, "run2", "trial-a", sample_metrics)
        save_with_allocator(storage, temp_manager, "run3", "trial-a", sample_metrics)

        # Delete latest run
        latest = temp_manager.get_latest_run()
        temp_manager.delete_run(latest)

        # Only 2 runs exist now
        runs = temp_manager.list_runs()
        assert len(runs) == 2

        # Next ID should be 4 (not 3)
        next_id = temp_manager.get_next_id()
        assert next_id == 4

    def test_delete_middle_leaves_gap(
        self, temp_manager, sample_metrics, auto_increment_timestamps
    ):
        """Test deleting middle run creates gap but doesn't reuse ID."""
        from fabricgym._infrastructure.storage.filesystem import FileSystemRepository

        storage = FileSystemRepository(temp_manager.results_root)

        save_with_allocator(storage, temp_manager, "run1", "trial-a", sample_metrics)
        save_with_allocator(storage, temp_manager, "run2", "trial-a", sample_metrics)
        save_with_allocator(storage, temp_manager, "run3", "trial-a", sample_metrics)

        # Delete middle run (by timestamp)
        runs = temp_manager.list_runs()
        runs_sorted = sorted(runs, key=lambda r: r.run_dir.name)
        middle_run = runs_sorted[1]
        temp_manager.delete_run(middle_run)

        # 2 runs exist now
        runs = temp_manager.list_runs()
        assert len(runs) == 2

        # Next ID should be 4 (not 2)
        next_id = temp_manager.get_next_id()
        assert next_id == 4

    def test_delete_all_unprotected_keeps_counter(
        self, temp_manager, sample_metrics, auto_increment_timestamps
    ):
        """Test that deleting all unprotected runs keeps counter if protected exist."""
        from fabricgym._infrastructure.storage.filesystem import FileSystemRepository

        storage = FileSystemRepository(temp_manager.results_root)
        protection_mgr = ProtectionManager(temp_manager)

        save_with_allocator(storage, temp_manager, "run1", "trial-a", sample_metrics)
        save_with_allocator(storage, temp_manager, "run2", "trial-a", sample_metrics)
        save_with_allocator(storage, temp_manager, "run3", "trial-a", sample_metrics)

        # Protect middle run
        runs = temp_manager.list_runs()
        runs_sorted = sorted(runs, key=lambda r: r.run_dir.name)
        middle_run = runs_sorted[1]
        protection_mgr.protect_run(middle_run, reason="baseline")

        # Delete all (respecting protection)
        count, skipped = temp_manager.delete_all_runs(ignore_protection=False)
        assert count == 2
        assert len(skipped) == 1

        # Counter should NOT be reset (protected run still exists)
        counter_file = temp_manager.runs_dir / ".id_counter"
        assert counter_file.exists()

        # Next ID should continue from 3
        next_id = temp_manager.get_next_id()
        assert next_id == 4

    def test_delete_all_including_protected_can_reset(
        self, temp_manager, sample_metrics, auto_increment_timestamps
    ):
        """Test that clean --all followed by reset works."""
        from fabricgym._infrastructure.storage.filesystem import FileSystemRepository

        storage = FileSystemRepository(temp_manager.results_root)
        protection_mgr = ProtectionManager(temp_manager)

        save_with_allocator(storage, temp_manager, "run1", "trial-a", sample_metrics)
        save_with_allocator(storage, temp_manager, "run2", "trial-a", sample_metrics)

        # Protect latest run
        latest = temp_manager.get_latest_run()
        protection_mgr.protect_run(latest, reason="baseline")

        # Delete all (including protected)
        count, skipped = temp_manager.delete_all_runs(ignore_protection=True)
        assert count == 2
        assert len(skipped) == 0

        # Verify no runs remain
        runs = temp_manager.list_runs()
        assert len(runs) == 0

        # Reset counter
        temp_manager.reset_id_counter()

        # Next ID should be 1
        next_id = temp_manager.get_next_id()
        assert next_id == 1

    def test_deleting_some_runs_keeps_counter(
        self, temp_manager, sample_metrics, auto_increment_timestamps
    ):
        """Test that partial deletions don't affect counter."""
        from fabricgym._infrastructure.storage.filesystem import FileSystemRepository

        storage = FileSystemRepository(temp_manager.results_root)

        # Create 5 runs
        for i in range(1, 6):
            save_with_allocator(storage, temp_manager, f"run{i}", "trial-a", sample_metrics)

        # Verify all 5 exist
        runs = temp_manager.list_runs()
        assert len(runs) == 5

        # Delete 2nd and 4th runs (by position in sorted list)
        runs_sorted = sorted(runs, key=lambda r: r.run_dir.name)
        temp_manager.delete_run(runs_sorted[1])  # 2nd oldest
        temp_manager.delete_run(runs_sorted[3])  # 4th oldest

        # 3 runs exist (gaps at 2,4)
        runs = temp_manager.list_runs()
        assert len(runs) == 3

        # Counter should still be at 5, next should be 6
        next_id = temp_manager.get_next_id()
        assert next_id == 6


class TestIDCounterEdgeCases:
    """Tests for edge cases and error handling."""

    def test_get_next_id_creates_counter_file(self, tmp_path):
        """Test that get_next_id creates counter file if missing."""
        runs_dir = tmp_path / "runs"
        manager = ResultManager(results_root=tmp_path)
        counter_file = runs_dir / ".id_counter"

        assert not counter_file.exists()

        manager.get_next_id()

        assert counter_file.exists()

    def test_reset_when_no_counter_is_safe(self, tmp_path):
        """Test that resetting when no counter exists doesn't error."""
        runs_dir = tmp_path / "runs"
        manager = ResultManager(results_root=tmp_path)
        counter_file = runs_dir / ".id_counter"

        assert not counter_file.exists()

        # Should not raise
        manager.reset_id_counter()

        assert not counter_file.exists()

    def test_concurrent_id_generation(self, tmp_path):
        """Test that concurrent get_next_id calls don't conflict."""
        runs_dir = tmp_path / "runs"

        # Simulate concurrent managers
        manager1 = ResultManager(results_root=tmp_path)
        manager2 = ResultManager(results_root=tmp_path)

        id1 = manager1.get_next_id()
        id2 = manager2.get_next_id()
        id3 = manager1.get_next_id()

        # Should get sequential IDs
        assert id1 == 1
        assert id2 == 2
        assert id3 == 3

    def test_id_survives_manager_restart(self, tmp_path, sample_metrics):
        """Test that ID counter survives across sessions."""
        from fabricgym._infrastructure.storage.filesystem import FileSystemRepository

        runs_dir = tmp_path / "runs"

        # Session 1: Create runs
        manager1 = ResultManager(results_root=tmp_path)
        storage1 = FileSystemRepository(tmp_path)

        save_with_allocator(storage1, manager1, "2025-01-01T10-00-00", "trial-a", sample_metrics)
        save_with_allocator(storage1, manager1, "2025-01-01T10-01-00", "trial-a", sample_metrics)

        # Session 2: New manager instance
        manager2 = ResultManager(results_root=tmp_path)
        next_id = manager2.get_next_id()

        # Should continue from 2, get 3
        assert next_id == 3
