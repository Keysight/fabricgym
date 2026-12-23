"""
Multi-rank workload coordinator.

Coordinates execution across multiple hosts (ranks) for distributed workloads
like iperf3 traffic patterns.
"""

import concurrent.futures
import subprocess
from pathlib import Path

import structlog

from fabricgym._application.exceptions import WorkloadError
from fabricgym._infrastructure.workloads.executor import Executor

logger = structlog.get_logger(__name__)


class RankInfo:
    """Information about a single rank."""

    def __init__(self, rank_id: int, name: str, ip: str, executor: Executor):
        """
        Initialize rank info.

        Args:
            rank_id: Rank ID (0-indexed)
            name: Host name
            ip: IP address for communication
            executor: Executor for running commands on this host
        """
        self.rank_id = rank_id
        self.name = name
        self.ip = ip
        self.executor = executor


class RankCoordinator:
    """
    Coordinates multi-rank workload execution: copies a script to every rank's
    host and runs one command on all ranks in parallel, one result per rank.

    Example:
        >>> coordinator = RankCoordinator(ranks)
        >>> coordinator.deploy_script(script_path, "/tmp/workload.py")
        >>> results = coordinator.execute_on_all_ranks(
        ...     "python3 /tmp/workload.py --rank {rank_id} --num-ranks {num_ranks}"
        ... )
    """

    def __init__(self, ranks: list[RankInfo], base_port: int = 6000):
        """
        Initialize coordinator.

        Args:
            ranks: List of RankInfo objects
            base_port: Base port for rank communication
        """
        self.ranks = ranks
        self.base_port = base_port
        self.num_ranks = len(ranks)

        logger.info("coordinator_initialized", num_ranks=self.num_ranks, base_port=base_port)

    def deploy_script(self, local_script: Path, remote_path: str) -> None:
        """
        Deploy script to all ranks, deduplicating copies to same host.

        For several NICs on one host (nic-host), only copies once.
        For containerlab (different containers), copies to each container.

        Args:
            local_script: Local path to script
            remote_path: Destination path on each rank

        Raises:
            WorkloadError: If deployment fails
        """
        logger.info("deploying_script_to_ranks", script=str(local_script), num_ranks=self.num_ranks)

        # Track which executors have already received the file
        # For SSH: key is ssh_host, for Docker: key is container_id
        deployed_to = set()

        for rank in self.ranks:
            # Get unique identifier for this executor (host or container)
            from fabricgym._infrastructure.workloads.executor import DockerExecutor, SSHExecutor

            if isinstance(rank.executor, SSHExecutor):
                target_id = rank.executor.ssh_host
            elif isinstance(rank.executor, DockerExecutor):
                target_id = rank.executor.container_id
            else:
                # Unknown executor type, copy to be safe
                target_id = f"unknown_{rank.rank_id}"

            # Skip if already deployed to this target
            if target_id in deployed_to:
                logger.debug("script_already_deployed", rank_id=rank.rank_id, target=target_id)
                continue

            try:
                rank.executor.copy_file(local_script, remote_path)
                deployed_to.add(target_id)
                logger.debug(
                    "script_deployed", rank_id=rank.rank_id, host=rank.name, target=target_id
                )
            except Exception as e:
                logger.error(
                    "script_deploy_failed", rank_id=rank.rank_id, host=rank.name, error=str(e)
                )
                raise WorkloadError(
                    f"Failed to deploy script to rank {rank.rank_id} ({rank.name}): {e}"
                ) from e

        logger.info(
            "script_deployment_complete", num_copies=len(deployed_to), num_ranks=self.num_ranks
        )

    def execute_on_all_ranks(
        self, command_template: str, timeout: int = 120
    ) -> list[subprocess.CompletedProcess]:
        """
        Execute command on all ranks in parallel.

        Args:
            command_template: Command to execute (can include {rank_id}, {num_ranks}, etc.)
            timeout: Command timeout in seconds

        Returns:
            List of CompletedProcess results (one per rank)

        Raises:
            WorkloadError: If any rank fails
        """

        logger.info(
            "executing_on_all_ranks", num_ranks=self.num_ranks, command=command_template[:100]
        )

        def execute_rank(rank: RankInfo) -> subprocess.CompletedProcess:
            """Execute command on single rank."""
            command = command_template.format(
                rank_id=rank.rank_id,
                num_ranks=self.num_ranks,
                rank_name=rank.name,
                rank_ip=rank.ip,
                base_port=self.base_port,
            )

            logger.debug("rank_executing", rank_id=rank.rank_id, command=command[:100])

            try:
                result = rank.executor.execute(command, timeout=timeout)

                logger.debug("rank_completed", rank_id=rank.rank_id, returncode=result.returncode)

                return result

            except Exception as e:
                logger.error("rank_execution_failed", rank_id=rank.rank_id, error=str(e))
                raise WorkloadError(f"Rank {rank.rank_id} ({rank.name}) failed: {e}") from e

        # Execute on all ranks concurrently. Iterate `futures` in submission
        # order (not `as_completed`) so `results[i]` always corresponds to
        # rank `i` — callers that need one rank's output read `results[0]`
        # as the authoritative rank-0 output.
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.num_ranks) as executor:
            futures = [executor.submit(execute_rank, rank) for rank in self.ranks]

            results = []
            for rank, future in zip(self.ranks, futures, strict=True):
                try:
                    results.append(future.result())
                except Exception as e:
                    logger.error("rank_future_failed", rank_id=rank.rank_id, error=str(e))
                    raise

        return results

    def build_peer_string(self) -> str:
        """
        Build a comma-separated peer list.

        Returns:
            Comma-separated list of "ip:port" for each rank

        Example:
            "10.0.1.1:6000,10.0.1.2:6000,10.0.1.3:6000"
        """
        peers = []
        for rank in self.ranks:
            peers.append(f"{rank.ip}:{self.base_port}")
        return ",".join(peers)
