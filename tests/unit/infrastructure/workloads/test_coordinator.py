"""Unit tests for RankCoordinator."""

import subprocess
from unittest.mock import Mock

import pytest

from fabricgym._application.exceptions import WorkloadError
from fabricgym._infrastructure.workloads.coordinator import RankCoordinator, RankInfo


@pytest.fixture
def mock_executor():
    """Create a mock executor."""
    executor = Mock()
    executor.execute.return_value = subprocess.CompletedProcess(
        args=[], returncode=0, stdout="success\n", stderr=""
    )
    executor.copy_file.return_value = None
    return executor


@pytest.fixture
def sample_ranks():
    """Create sample ranks for testing with individual mock executors."""
    ranks = []
    for i in range(4):
        # Create individual mock for each rank
        executor = Mock()
        executor.execute.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=f"rank{i}\n", stderr=""
        )
        executor.copy_file.return_value = None

        rank = RankInfo(rank_id=i, name=f"host{i}", ip=f"10.0.1.{i + 1}", executor=executor)
        ranks.append(rank)
    return ranks


class TestRankInfo:
    """Test RankInfo dataclass."""

    def test_create_rank_info(self, mock_executor):
        """Test creating RankInfo."""
        rank = RankInfo(rank_id=0, name="host0", ip="10.0.1.1", executor=mock_executor)

        assert rank.rank_id == 0
        assert rank.name == "host0"
        assert rank.ip == "10.0.1.1"
        assert rank.executor == mock_executor


class TestRankCoordinator:
    """Test RankCoordinator."""

    def test_init(self, sample_ranks):
        """Test coordinator initialization."""
        coordinator = RankCoordinator(sample_ranks, base_port=6000)

        assert coordinator.num_ranks == 4
        assert coordinator.base_port == 6000
        assert len(coordinator.ranks) == 4

    def test_deploy_script_success(self, sample_ranks, tmp_path):
        """Test deploying script to all ranks."""
        script = tmp_path / "test.py"
        script.write_text("print('test')")

        coordinator = RankCoordinator(sample_ranks)
        coordinator.deploy_script(script, "/tmp/test.py")

        # Verify copy_file called for each rank
        for rank in sample_ranks:
            rank.executor.copy_file.assert_called_once_with(script, "/tmp/test.py")

    def test_deploy_script_failure(self, sample_ranks, tmp_path):
        """Test deploy script handles failures."""
        script = tmp_path / "test.py"
        script.write_text("print('test')")

        # Make first rank's executor fail
        sample_ranks[0].executor.copy_file.side_effect = Exception("Copy failed")

        coordinator = RankCoordinator(sample_ranks)

        with pytest.raises(WorkloadError) as exc_info:
            coordinator.deploy_script(script, "/tmp/test.py")

        assert "Failed to deploy" in str(exc_info.value)
        assert "rank 0" in str(exc_info.value)

    def test_deploy_script_deduplication_ssh(self, tmp_path):
        """Test script deployment deduplicates for same SSH host (nic-host case)."""
        from unittest.mock import Mock

        from fabricgym._infrastructure.workloads.executor import SSHExecutor

        script = tmp_path / "test.py"
        script.write_text("print('test')")

        # Create 4 ranks all on same SSH host (like a nic-host rig with 4 NICs)
        mock_executor = Mock(spec=SSHExecutor)
        mock_executor.ssh_host = "host@example.com"

        ranks = [
            RankInfo(rank_id=i, name=f"nic{i}", ip=f"10.0.1.{i + 1}", executor=mock_executor)
            for i in range(4)
        ]

        coordinator = RankCoordinator(ranks)
        coordinator.deploy_script(script, "/tmp/test.py")

        # Should only copy once, not 4 times
        assert mock_executor.copy_file.call_count == 1
        mock_executor.copy_file.assert_called_once_with(script, "/tmp/test.py")

    def test_deploy_script_no_deduplication_docker(self, tmp_path):
        """Test script deployment does NOT deduplicate for different containers."""
        from unittest.mock import Mock

        from fabricgym._infrastructure.workloads.executor import DockerExecutor

        script = tmp_path / "test.py"
        script.write_text("print('test')")

        # Create 4 ranks each in different container (like containerlab)
        ranks = []
        for i in range(4):
            mock_executor = Mock(spec=DockerExecutor)
            mock_executor.container_id = f"container_{i}"
            ranks.append(
                RankInfo(rank_id=i, name=f"host{i}", ip=f"10.0.1.{i + 1}", executor=mock_executor)
            )

        coordinator = RankCoordinator(ranks)
        coordinator.deploy_script(script, "/tmp/test.py")

        # Should copy to each container
        for rank in ranks:
            rank.executor.copy_file.assert_called_once_with(script, "/tmp/test.py")

    def test_execute_on_all_ranks_success(self, sample_ranks):
        """Test executing command on all ranks."""
        coordinator = RankCoordinator(sample_ranks, base_port=6000)

        results = coordinator.execute_on_all_ranks(
            "echo 'rank {rank_id} of {num_ranks}'", timeout=10
        )

        assert len(results) == 4
        # Verify each executor was called
        for rank in sample_ranks:
            rank.executor.execute.assert_called_once()

    def test_execute_on_all_ranks_with_templating(self, sample_ranks):
        """Test command templating with rank variables."""
        coordinator = RankCoordinator(sample_ranks, base_port=7000)

        results = coordinator.execute_on_all_ranks(
            "python test.py --rank {rank_id} --total {num_ranks} --port {base_port}", timeout=10
        )

        # Verify each rank got correct templated command
        # Check that at least one rank has correct templating (concurrent order varies)
        all_commands = [rank.executor.execute.call_args[0][0] for rank in sample_ranks]

        # Verify rank 0's command
        rank0_cmd = next(cmd for cmd in all_commands if "--rank 0" in cmd)
        assert "--total 4" in rank0_cmd
        assert "--port 7000" in rank0_cmd

    def test_execute_on_all_ranks_preserves_rank_order(self):
        """Results[i] must correspond to rank i, regardless of completion order.

        Regression test for audit B1 (coordinator.py:172): `as_completed`
        yielded completion order, so `results[0]` was whichever rank finished
        first — not rank 0. Ring all-reduce callers rely on results[0] being
        the authoritative rank-0 output.
        """
        import time

        ranks = []
        # Make rank 0 the slowest so it finishes last under `as_completed`.
        # If the code preserves submission order, results[0] still ends up
        # being the rank-0 result.
        delays = [0.15, 0.0, 0.05, 0.10]
        for i, delay in enumerate(delays):
            executor = Mock()

            def make_exec(rank_i, d):
                def _exec(cmd, timeout=120):
                    time.sleep(d)
                    return subprocess.CompletedProcess(
                        args=[], returncode=0, stdout=f"rank{rank_i}\n", stderr=""
                    )

                return _exec

            executor.execute.side_effect = make_exec(i, delay)
            executor.copy_file.return_value = None
            ranks.append(RankInfo(rank_id=i, name=f"h{i}", ip=f"10.0.1.{i + 1}", executor=executor))

        coordinator = RankCoordinator(ranks)
        results = coordinator.execute_on_all_ranks("echo test", timeout=10)

        assert [r.stdout.strip() for r in results] == ["rank0", "rank1", "rank2", "rank3"]

    def test_execute_on_all_ranks_failure(self, sample_ranks):
        """Test that rank failure raises WorkloadError."""
        # Make rank 2 fail
        sample_ranks[2].executor.execute.side_effect = Exception("Rank crashed")

        coordinator = RankCoordinator(sample_ranks)

        with pytest.raises(WorkloadError) as exc_info:
            coordinator.execute_on_all_ranks("echo test", timeout=10)

        assert "Rank 2" in str(exc_info.value) or "failed" in str(exc_info.value).lower()

    def test_build_peer_string(self, sample_ranks):
        """Test building peer connection string."""
        coordinator = RankCoordinator(sample_ranks, base_port=6000)

        peer_string = coordinator.build_peer_string()

        expected = "10.0.1.1:6000,10.0.1.2:6000,10.0.1.3:6000,10.0.1.4:6000"
        assert peer_string == expected

    def test_build_peer_string_custom_port(self, sample_ranks):
        """Test peer string with custom base port."""
        coordinator = RankCoordinator(sample_ranks, base_port=7000)

        peer_string = coordinator.build_peer_string()

        assert ":7000" in peer_string
        assert peer_string.startswith("10.0.1.1:7000")
