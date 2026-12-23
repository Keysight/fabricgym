"""
Protocol interfaces for workload execution.

Defines contracts that workload runners must implement.
"""

from typing import Protocol, Union

from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._domain.results import WorkloadMetrics
from fabricgym._domain.workload import Workload
from fabricgym._infrastructure.workloads.process_log import WorkloadResult


class WorkloadRunner(Protocol):
    """
    Interface for workload execution.

    Implementations:
    - TrafficRunner: iperf3 traffic patterns (``iperf3``, ``traffic``)

    Since: v1.0.0
    """

    def run(
        self, workload: Workload, topology: DeployedTopology
    ) -> Union[WorkloadMetrics, WorkloadResult]:
        """
        Execute workload on deployed topology.

        Args:
            workload: Workload configuration
            topology: Deployed topology

        Returns:
            WorkloadMetrics or WorkloadResult (metrics + optional process logs)

        Raises:
            WorkloadError: If execution fails
        """
        ...
