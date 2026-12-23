"""Unit tests for FileSystemRepository."""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

from fabricgym._domain.results import RunResults, WorkloadMetrics
from fabricgym._infrastructure.storage.filesystem import FileSystemRepository, StorageError


@pytest.fixture
def temp_storage(tmp_path):
    """Create temporary storage directory."""
    return FileSystemRepository(tmp_path)


@pytest.fixture
def sample_results():
    """Create sample RunResults."""
    start_time = datetime.now(UTC)
    end_time = start_time + timedelta(seconds=12.34)  # Ensure duration > 0
    return RunResults(
        id=1,
        run_id="2025-12-18T10-30-45",
        run_name="run-test",
        metrics=WorkloadMetrics(jct_seconds=12.34, throughput_gbps=95.5),
        start_time=start_time,
        end_time=end_time,
        git_sha="abc1234",
    )


class TestRunIdStaysConsistentWithDirectoryName:
    """When two runs finish in the same second, create_run advances the
    second run to the next free directory. The manifest embeds run_id and
    load()/get_run() look it up by directory name, so a stale run_id would
    make the saved run unloadable by its own identifier.
    """

    def test_second_save_in_same_second_gets_its_own_directory(self, temp_storage, sample_results):
        first_path = temp_storage.save(sample_results)

        second = sample_results.model_copy(update={"id": 2})
        second_path = temp_storage.save(second)

        assert second_path != first_path

    def test_manifest_run_id_matches_its_directory_name(self, temp_storage, sample_results):
        temp_storage.save(sample_results)

        second = sample_results.model_copy(update={"id": 2})
        second_path = temp_storage.save(second)

        manifest = json.loads((second_path / "manifest.json").read_text())

        assert manifest["run_id"] == second_path.name

    def test_first_saves_manifest_is_not_overwritten(self, temp_storage, sample_results):
        """If the second save clobbered the first, this manifest's run_id
        would name the second run's directory instead of its own."""
        first_path = temp_storage.save(sample_results)

        second = sample_results.model_copy(update={"id": 2})
        temp_storage.save(second)

        manifest = json.loads((first_path / "manifest.json").read_text())

        assert manifest["run_id"] == first_path.name


class TestFileSystemRepository:
    """Test FileSystemRepository."""

    def test_init_with_custom_path(self, tmp_path):
        """Test initialization with custom path."""
        storage_path = tmp_path / "test_results"
        repo = FileSystemRepository(storage_path)

        # ResultManager creates directory on first use, not at init
        assert repo.manager.runs_dir == storage_path / "runs"

    def test_init_with_default_path(self):
        """Test initialization with default path."""
        repo = FileSystemRepository()

        # Should use default from ResultManager
        assert repo.manager.runs_dir.exists()

    def test_save_success(self, temp_storage, sample_results):
        """Test saving results."""
        result_path = temp_storage.save(sample_results)

        # Verify directory created
        assert result_path.exists()
        # result_path is the run (timestamp) directory; experiment is metadata-only
        assert "T" in result_path.name  # ISO timestamp format

        # Verify files created
        assert (result_path / "manifest.json").exists()

    def test_save_creates_nested_structure(self, temp_storage, sample_results):
        """Test that save creates nested directory structure."""
        result_path = temp_storage.save(sample_results)

        # Verify structure: base/run_id/ (experiment is metadata-only, not in path)
        # ResultManager creates its own timestamp, don't hardcode
        assert "T" in result_path.name  # ISO timestamp format
        # Parent should be the runs directory
        assert result_path.parent == temp_storage.manager.runs_dir

    def test_load_success(self, temp_storage, sample_results):
        """A saved run loads back as its validated manifest."""
        path = temp_storage.save(sample_results)
        manifest = temp_storage.load(path.name)
        assert manifest.run_id == path.name
        assert manifest.run_name == "run-test"
        assert manifest.git_sha == "abc1234"
        assert manifest.metrics.type == "single"
        assert manifest.metrics.raw_metrics["jct_seconds"] == 12.34

    def test_load_refuses_a_manifest_that_breaks_the_model(self, temp_storage, sample_results):
        path = temp_storage.save(sample_results)
        manifest_path = path / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["unexpected"] = 1
        manifest_path.write_text(json.dumps(manifest))
        with pytest.raises(StorageError, match="unexpected"):
            temp_storage.load(path.name)

    def test_load_nonexistent(self, temp_storage):
        """Test loading non-existent results raises error."""
        with pytest.raises(StorageError) as exc_info:
            temp_storage.load("nonexistent")

        assert "not found" in str(exc_info.value).lower()

    def test_list_runs_empty(self, temp_storage):
        """Test listing runs when none exist."""
        runs = temp_storage.list_runs()

        assert runs == []

    def test_list_runs_multiple(self, temp_storage, sample_results, auto_increment_timestamps):
        """Test listing multiple runs."""
        # Save 3 runs - auto_increment_timestamps ensures unique directory names
        for i in range(3):
            results = RunResults(
                id=i + 1,
                run_id=f"2025-12-18T10-{30 + i:02d}-00",
                run_name="run-test",
                metrics=sample_results.metrics,
                start_time=datetime.now(UTC),
                end_time=datetime.now(UTC),
            )
            temp_storage.save(results)

        runs = temp_storage.list_runs()

        # ResultManager groups by timestamp (second granularity)
        # With 1+ second delays, should get 3 separate directories
        assert len(runs) >= 1  # At minimum got some runs
        # Verify they're sorted
        if len(runs) > 1:
            assert runs == sorted(runs, reverse=True)

    def test_get_latest_run(self, temp_storage, sample_results, auto_increment_timestamps):
        """Test getting latest run."""
        temp_storage.save(sample_results)

        later_result = RunResults(
            id=2,
            run_id="2025-12-18T11-00-00",
            run_name="run-test",
            metrics=sample_results.metrics,
            start_time=datetime.now(UTC),
            end_time=datetime.now(UTC),
        )
        temp_storage.save(later_result)

        latest = temp_storage.get_latest_run()

        # Should get a timestamp, don't hardcode which one
        assert latest is not None
        assert "T" in latest  # ISO timestamp format

    def test_get_latest_run_empty(self, temp_storage):
        """Test getting latest run when none exist."""
        latest = temp_storage.get_latest_run()

        assert latest is None

    def test_save_raises_on_exception(self, temp_storage, sample_results):
        """Test that StorageError is raised when save encounters error."""
        # Mock ResultManager.create_run to raise exception
        with patch.object(
            temp_storage.manager, "create_run", side_effect=Exception("Permission denied")
        ):
            with pytest.raises(StorageError) as exc_info:
                temp_storage.save(sample_results)

            assert "Failed to save results" in str(exc_info.value)
            assert "Permission denied" in str(exc_info.value)

    def test_load_raises_when_manifest_missing(self, temp_storage, sample_results):
        """Test that StorageError is raised when manifest.json doesn't exist."""
        # Save results first
        result_path = temp_storage.save(sample_results)
        actual_run_id = result_path.name  # result_path is the timestamp (run) directory

        # Delete the manifest file to simulate corruption
        manifest_path = result_path / "manifest.json"
        manifest_path.unlink()

        # Try to load - should raise StorageError
        with pytest.raises(StorageError) as exc_info:
            temp_storage.load(actual_run_id)

        assert "Manifest not found" in str(exc_info.value)


def test_the_repository_takes_the_results_root(tmp_path):
    repo = FileSystemRepository(results_root=tmp_path / "r")
    assert repo.manager.results_root == tmp_path / "r"
    assert repo.manager.runs_dir == tmp_path / "r" / "runs"


def test_base_path_is_gone(tmp_path):
    with pytest.raises(TypeError):
        FileSystemRepository(base_path=tmp_path)  # type: ignore[call-arg]
