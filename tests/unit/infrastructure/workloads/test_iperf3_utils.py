"""Unit tests for iperf3_utils shared helpers."""

from unittest.mock import Mock, call

import pytest

from fabricgym._application.exceptions import WorkloadError
from fabricgym._infrastructure.workloads.executor import (
    DockerExecutor,
    ExecutionError,
    SSHExecutor,
)
from fabricgym._infrastructure.workloads.iperf3_utils import (
    ensure_iperf3_installed,
    require_iperf3_version,
    stop_iperf3_processes,
)


class TestEnsureIperf3Installed:
    """Test ensure_iperf3_installed helper."""

    def test_skips_when_iperf3_exists(self):
        """Installation is skipped when iperf3 is already present."""
        mock_rank = Mock()
        mock_check_result = Mock()
        mock_check_result.returncode = 0  # iperf3 exists
        mock_rank.executor.execute.return_value = mock_check_result

        mock_coordinator = Mock()
        mock_coordinator.ranks = [mock_rank]

        ensure_iperf3_installed(mock_coordinator)

        # Only the `which iperf3` probe is executed.
        assert mock_rank.executor.execute.call_count == 1
        check_call = mock_rank.executor.execute.call_args_list[0]
        assert check_call[0][0] == "which iperf3"
        assert check_call[1]["timeout"] == 10

    def test_installs_on_docker_when_missing(self):
        """Docker executors are installed via apk when iperf3 is missing."""
        mock_executor = Mock(spec=DockerExecutor)
        mock_check_result = Mock()
        mock_check_result.returncode = 1  # iperf3 not found
        mock_install_result = Mock()
        mock_install_result.returncode = 0
        mock_executor.execute.side_effect = [mock_check_result, mock_install_result]

        mock_rank = Mock()
        mock_rank.rank_id = 0
        mock_rank.executor = mock_executor

        mock_coordinator = Mock()
        mock_coordinator.ranks = [mock_rank]

        ensure_iperf3_installed(mock_coordinator)

        # Probe + install
        assert mock_executor.execute.call_count == 2
        install_call = mock_executor.execute.call_args_list[1]
        assert install_call[0][0] == "apk add --no-cache iperf3"
        assert install_call[1]["timeout"] == 60

    def test_raises_with_default_message_when_missing_on_ssh(self):
        """SSH hosts raise WorkloadError with the default error message."""
        mock_executor = Mock(spec=SSHExecutor)
        mock_check_result = Mock()
        mock_check_result.returncode = 1
        mock_executor.execute.return_value = mock_check_result

        mock_rank = Mock()
        mock_rank.rank_id = 7
        mock_rank.executor = mock_executor

        mock_coordinator = Mock()
        mock_coordinator.ranks = [mock_rank]

        with pytest.raises(WorkloadError) as exc_info:
            ensure_iperf3_installed(mock_coordinator)

        msg = str(exc_info.value)
        assert msg == ("iperf3 not found on rank 7. Install with: sudo apt-get install -y iperf3")

    def test_checks_each_rank_individually(self):
        """Each rank is probed and installed independently."""
        # Rank 0: already installed
        rank0_executor = Mock(spec=DockerExecutor)
        rank0_check = Mock(returncode=0)
        rank0_executor.execute.return_value = rank0_check
        rank0 = Mock(rank_id=0, executor=rank0_executor)

        # Rank 1: missing + installed
        rank1_executor = Mock(spec=DockerExecutor)
        rank1_check = Mock(returncode=1)
        rank1_install = Mock(returncode=0)
        rank1_executor.execute.side_effect = [rank1_check, rank1_install]
        rank1 = Mock(rank_id=1, executor=rank1_executor)

        mock_coordinator = Mock()
        mock_coordinator.ranks = [rank0, rank1]

        ensure_iperf3_installed(mock_coordinator)

        assert rank0_executor.execute.call_count == 1
        assert rank1_executor.execute.call_count == 2


class TestStopIperf3Processes:
    """Test stop_iperf3_processes helper."""

    def test_sends_pkill_to_every_rank(self):
        """Each rank gets the exact `pkill -9 iperf3 || true` command."""
        rank0 = Mock(rank_id=0)
        rank1 = Mock(rank_id=1)

        mock_coordinator = Mock()
        mock_coordinator.ranks = [rank0, rank1]

        stop_iperf3_processes(mock_coordinator)

        expected = call("pkill -9 iperf3 || true", timeout=10)
        assert rank0.executor.execute.call_args_list == [expected]
        assert rank1.executor.execute.call_args_list == [expected]

    def test_swallows_per_rank_failures(self):
        """Failures on one rank do not prevent cleanup of others."""
        rank0 = Mock(rank_id=0)
        rank0.executor.execute.side_effect = RuntimeError("boom")
        rank1 = Mock(rank_id=1)

        mock_coordinator = Mock()
        mock_coordinator.ranks = [rank0, rank1]

        # Must not raise even though rank0 failed.
        stop_iperf3_processes(mock_coordinator)

        rank1.executor.execute.assert_called_once_with("pkill -9 iperf3 || true", timeout=10)

    def test_accepts_custom_log_keys(self):
        """Callers may override log keys to preserve historical telemetry."""
        rank0 = Mock(rank_id=0)

        mock_coordinator = Mock()
        mock_coordinator.ranks = [rank0]

        # Simply ensure no exception is raised when custom keys are supplied.
        stop_iperf3_processes(
            mock_coordinator,
            start_log_key="stopping_iperf3_servers",
            per_rank_fail_log_key="server_stop_failed",
            done_log_key="servers_stopped",
        )

        rank0.executor.execute.assert_called_once_with("pkill -9 iperf3 || true", timeout=10)


def _version_rank(name: str, banner: str | Exception) -> Mock:
    rank = Mock()
    rank.name = name
    if isinstance(banner, Exception):
        rank.executor.execute.side_effect = banner
    else:
        rank.executor.execute.return_value = Mock(returncode=0, stdout=banner, stderr="")
    return rank


class TestRequireIperf3Version:
    """Test require_iperf3_version helper."""

    def test_require_version_accepts_3_16(self):
        coordinator = Mock()
        coordinator.ranks = [
            _version_rank("h1", "iperf 3.16 (cJSON 1.7.15)\nLinux x"),
            _version_rank("h2", "iperf 3.19.1 (cJSON 1.7.15)"),
        ]

        require_iperf3_version(coordinator)

        coordinator.ranks[0].executor.execute.assert_called_once_with(
            "iperf3 --version", timeout=10
        )

    def test_require_version_names_old_host(self):
        coordinator = Mock()
        coordinator.ranks = [
            _version_rank("h1", "iperf 3.17 (cJSON 1.7.15)"),
            _version_rank("h2", "iperf 3.12 (cJSON 1.7.15)"),
        ]

        with pytest.raises(WorkloadError) as excinfo:
            require_iperf3_version(coordinator)

        message = str(excinfo.value)
        assert "h2" in message
        assert "3.12" in message
        assert "3.16" in message

    def test_require_version_names_missing_host(self):
        coordinator = Mock()
        coordinator.ranks = [
            _version_rank("h1", "iperf 3.16"),
            _version_rank("h3", ExecutionError("exec: iperf3: not found")),
        ]

        with pytest.raises(WorkloadError, match="not installed on h3"):
            require_iperf3_version(coordinator)

    def test_require_version_rejects_unrecognised_output(self):
        coordinator = Mock()
        coordinator.ranks = [_version_rank("h1", "something else")]

        with pytest.raises(WorkloadError, match="h1"):
            require_iperf3_version(coordinator)
