"""
Shared iperf3 helpers for workload runners.

The iperf3-based runners need to (a) ensure iperf3 is available, at a recent
enough version, on every rank before starting a test and (b) pkill any
stragglers during cleanup. This module centralizes those behaviors.
"""

import re

import structlog

from fabricgym._application.exceptions import WorkloadError
from fabricgym._infrastructure.workloads.coordinator import RankCoordinator
from fabricgym._infrastructure.workloads.executor import DockerExecutor, ExecutionError

logger = structlog.get_logger(__name__)

# Multi-threaded ``-P`` (one thread per stream) arrived in 3.16; older servers
# cap parallel streams at one core.
MIN_IPERF3_VERSION = (3, 16)
_VERSION_RE = re.compile(r"iperf\s+(\d+)\.(\d+)")


def ensure_iperf3_installed(coordinator: RankCoordinator) -> None:
    """
    Ensure iperf3 is installed on every rank in ``coordinator``.

    For containerlab (``DockerExecutor``) ranks, missing iperf3 is installed
    via ``apk add --no-cache iperf3``. For any other executor (e.g. SSH to a
    lab host), missing iperf3 raises ``WorkloadError`` — we refuse to run an
    apt-get against a user-owned machine.

    Args:
        coordinator: Rank coordinator whose ranks to probe.

    Raises:
        WorkloadError: If iperf3 is missing on a non-Docker rank.
    """
    logger.info("checking_iperf3_installation")

    for rank in coordinator.ranks:
        check_cmd = "which iperf3"
        result = rank.executor.execute(check_cmd, timeout=10)

        if result.returncode != 0:
            if isinstance(rank.executor, DockerExecutor):
                logger.info("installing_iperf3", rank_id=rank.rank_id)
                install_cmd = "apk add --no-cache iperf3"
                rank.executor.execute(install_cmd, timeout=60)
            else:
                raise WorkloadError(
                    f"iperf3 not found on rank {rank.rank_id}. "
                    "Install with: sudo apt-get install -y iperf3"
                )

    logger.info("iperf3_available_on_all_ranks")


def stop_iperf3_processes(
    coordinator: RankCoordinator,
    *,
    start_log_key: str = "stopping_iperf3_processes",
    per_rank_fail_log_key: str = "stop_failed",
    done_log_key: str = "iperf3_stopped",
) -> None:
    """
    Send ``pkill -9 iperf3 || true`` to every rank, best-effort.

    Failures on individual ranks are logged as warnings but do not propagate —
    cleanup must continue even if one rank is unreachable. Log keys are
    parameterized so callers can keep their own event names.

    Args:
        coordinator: Rank coordinator whose ranks to clean up.
        start_log_key: Log event emitted before iterating ranks.
        per_rank_fail_log_key: Log event emitted on per-rank failures.
        done_log_key: Log event emitted after cleanup completes.
    """
    logger.info(start_log_key)

    for rank in coordinator.ranks:
        stop_cmd = "pkill -9 iperf3 || true"
        try:
            rank.executor.execute(stop_cmd, timeout=10)
        except Exception as e:
            logger.warning(per_rank_fail_log_key, rank_id=rank.rank_id, error=str(e))

    logger.info(done_log_key)


def require_iperf3_version(coordinator: RankCoordinator) -> None:
    """
    Require iperf3 >= ``MIN_IPERF3_VERSION`` on every rank in ``coordinator``.

    Args:
        coordinator: Rank coordinator whose ranks to probe.

    Raises:
        WorkloadError: Naming the first host where iperf3 is missing, reports
            an unrecognised version, or is older than the minimum.
    """
    minimum = ".".join(str(part) for part in MIN_IPERF3_VERSION)
    for rank in coordinator.ranks:
        try:
            result = rank.executor.execute("iperf3 --version", timeout=10)
        except ExecutionError as exc:
            raise WorkloadError(f"iperf3 is not installed on {rank.name} ({exc})") from exc
        banner = f"{result.stdout}\n{result.stderr}"
        match = _VERSION_RE.search(banner)
        if match is None:
            raise WorkloadError(
                f"could not read the iperf3 version on {rank.name}: {banner.strip()[:100]!r}"
            )
        found = (int(match.group(1)), int(match.group(2)))
        if found < MIN_IPERF3_VERSION:
            raise WorkloadError(
                f"iperf3 {found[0]}.{found[1]} on {rank.name} is older than the required {minimum}"
            )
