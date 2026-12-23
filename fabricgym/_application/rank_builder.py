from __future__ import annotations

from fabricgym._domain.fabric.credentials import CredentialStore
from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._infrastructure.fabric.executor_factory import create_executor
from fabricgym._infrastructure.workloads.coordinator import RankInfo


def create_ranks(
    deployed: DeployedTopology,
    credential_store: CredentialStore | None = None,
) -> list[RankInfo]:
    """Build a flat rank list from host nodes in a DeployedTopology."""
    ranks = []
    for i, node in enumerate(deployed.hosts()):
        if node.executor.type == "ssh" and not (node.executor.model_extra or {}).get("interface"):
            raise ValueError(
                f"host '{node.name}' has no fabric interface (a hosts-only fabric, or the "
                "built-in localhost): this workload binds its traffic to the fabric NIC, "
                "and the management interface is never used"
            )
        if node.fabric_ip is None:
            raise ValueError(
                f"host '{node.name}' has no fabric IP (unmanaged L3); "
                "IP-based workloads require an addressed topology"
            )
        executor = create_executor(node.executor, credential_store=credential_store)
        ranks.append(RankInfo(rank_id=i, name=node.name, ip=node.fabric_ip, executor=executor))
    return ranks
