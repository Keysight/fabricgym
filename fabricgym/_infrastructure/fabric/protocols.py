from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.credentials import CredentialStore
from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._infrastructure.fabric.destroy_plan import DestroyStep


class TeardownFailed(RuntimeError):
    """Destroy could not restore one or more nodes. Raised once, after every
    node has been attempted, before the deployed record is marked destroyed,
    so `cleanup fabric` can be rerun once the equipment is fixed."""


class PlatformDeployer(ABC):
    @abstractmethod
    def deploy(self, bound: BoundTopology) -> DeployedTopology: ...

    @abstractmethod
    def plan_destroy(
        self,
        deployed: DeployedTopology,
        credentials: CredentialStore | None,
        *,
        force: bool = False,
    ) -> list[DestroyStep]:
        """The steps destroying `deployed` will run, in order. Pure: reads
        only the deployed file's records (`platform`, `nodes`,
        `platform_stash`) and `credentials`, never the equipment."""
        ...

    @abstractmethod
    def _platform_destroy(self, deployed: DeployedTopology, *, force: bool = False) -> None:
        """Platform-specific teardown. Called by destroy(). Runs exactly the
        steps `plan_destroy` returns for the same input, in that order."""
        ...

    def destroy(
        self,
        deployed: DeployedTopology,
        *,
        reason: str = "cleanup_command",
        topology_path: Path | None = None,
        force: bool = False,
    ) -> None:
        self._platform_destroy(deployed, force=force)
        deployed.mark_destroyed(reason, path=topology_path)
        if topology_path is not None:
            # Preserve the yaml-language-server modeline now that domain
            # no longer emits it (A1: domain must not import validation).
            from fabricgym._validation.topology_lint import TopologyLinter

            TopologyLinter().fix_modeline(topology_path, "deployed_topology")
