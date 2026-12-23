"""Which managed gNMI collector container is this installation's, and the slot it holds.

The managed collector runs on the host network and serves Prometheus on port
9116, so a host has one collector slot, whoever fills it. Before this module
the start removed any container named ``fabricgym-gnmic``, which could be
another user's collector, or an attached stack's
(docs/site/contributing/design/installation.md#telemetry-ownership). Now each installation names its own ``fabricgym-gnmic-<id8>`` and labels
it (``fabricgym.bootstrap``, ``fabricgym.user``,
``fabricgym.component=gnmi-collector``, and ``fabricgym.run`` when a run
started it), and every start first sorts the containers that could hold the
slot:

- **mine**: my ``fabricgym.bootstrap`` label, or the pre-label name
  ``fabricgym-gnmic`` with this workspace's collector config as a bind-mount
  source. Removed, then mine is started.
- **stale**: another installation's, whose run marker says the run ended (the
  OTel collector's rule, ``run_marker_is_stale``). Removed, and the owner's
  user logged.
- **foreign**: anything else that is running, an attached stack's collector
  included. The start is refused with the container's name and owner user:
  taking the slot would cut off someone else's telemetry.

An exited foreign container is left alone and not refused: it binds no port
and its name is not mine.
"""

from __future__ import annotations

import enum
import json
import os
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import structlog

from fabricgym._application.exceptions import TelemetryError
from fabricgym._config.installation.identity import (
    COMPONENT_LABEL,
    RUN_LABEL,
    USER_LABEL,
    InstallationIdentity,
    LabelOwner,
    current_identity,
)
from fabricgym._results.run_scope import run_marker_is_stale

logger = structlog.get_logger(__name__)

COMPONENT = "gnmi-collector"
LEGACY_NAME = "fabricgym-gnmic"
"""The fixed name every managed collector had before the per-installation name."""
SLOT_PORT = 9116
# The config files a managed collector bind-mounts from the telemetry project
# directory: subscribe mode mounts gnmic.yaml, polling mode the same file as
# /app/gnmi_exporter.yaml. Both names count, so a hand-made layout still matches.
_OWN_CONFIG_NAMES = ("gnmic.yaml", "gnmi_exporter.yaml")


class Verdict(enum.Enum):
    MINE = "mine"
    STALE = "stale"
    FOREIGN = "foreign"


@dataclass(frozen=True)
class CollectorContainer:
    """A container that is, or may be, a managed gNMI collector."""

    id: str
    name: str
    labels: Mapping[str, str]
    mount_sources: tuple[str, ...]
    running: bool


def _docker(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=False)


def _inspect(refs: list[str]) -> list[CollectorContainer]:
    """``docker container inspect`` of ``refs``; a ref that names nothing is skipped."""
    if not refs:
        return []
    result = _docker(["container", "inspect", *refs])
    try:
        body = json.loads(result.stdout or "[]")
    except json.JSONDecodeError as e:
        raise TelemetryError(f"`docker container inspect` printed no JSON: {e}") from e
    return [
        CollectorContainer(
            id=item.get("Id", ""),
            name=str(item.get("Name", "")).lstrip("/"),
            labels=(item.get("Config") or {}).get("Labels") or {},
            mount_sources=tuple(str(m.get("Source", "")) for m in item.get("Mounts") or []),
            running=bool((item.get("State") or {}).get("Running")),
        )
        for item in body
    ]


def list_collectors() -> list[CollectorContainer]:
    """Every container labelled as a gNMI collector, plus one named ``fabricgym-gnmic``."""
    listed = _docker(
        ["ps", "-a", "--filter", f"label={COMPONENT_LABEL}={COMPONENT}", "--format", "{{.ID}}"]
    )
    if listed.returncode != 0:
        raise TelemetryError(
            f"Could not list gNMI collector containers: {listed.stderr.strip() or 'docker ps failed'}"
        )
    ids = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    found = _inspect(ids)
    known = {c.id for c in found}
    found += [c for c in _inspect([LEGACY_NAME]) if c.id not in known]
    return found


def _resolved(path: str | Path) -> str:
    try:
        return str(Path(path).expanduser().resolve())
    except OSError:
        return os.path.abspath(path)


class ManagedCollector:
    """This installation's managed gNMI collector container, by name and labels.

    Args:
        project_dir: The telemetry project directory whose ``gnmic.yaml`` the
            collector mounts; a pre-label collector mounting it is mine.
        identity: The installation; None means the one this process runs in.
        run_marker: The in-progress marker of the run that starts the
            collector, stamped as ``fabricgym.run`` so another installation
            can tell when the run has ended; None when no run started it.
    """

    def __init__(
        self,
        project_dir: Path,
        *,
        identity: InstallationIdentity | None = None,
        run_marker: Path | None = None,
    ) -> None:
        self.project_dir = project_dir
        self._identity = identity
        self.run_marker = run_marker

    @property
    def identity(self) -> InstallationIdentity:
        if self._identity is None:
            self._identity = current_identity()
        return self._identity

    @property
    def name(self) -> str:
        return f"{LEGACY_NAME}-{self.identity.id8}"

    def label_args(self) -> list[str]:
        """``--label`` arguments for the ``docker run`` that starts the collector."""
        run = None if self.run_marker is None else str(self.run_marker)
        return self.identity.docker_label_args(component=COMPONENT, run=run)

    def _own_configs(self) -> set[str]:
        return {_resolved(self.project_dir / n) for n in _OWN_CONFIG_NAMES} | {
            os.path.abspath(self.project_dir / n) for n in _OWN_CONFIG_NAMES
        }

    def classify(self, container: CollectorContainer) -> Verdict:
        owner = self.identity.label_owner(container.labels)
        if owner is LabelOwner.MINE:
            return Verdict.MINE
        if owner is LabelOwner.OTHER:
            stale = run_marker_is_stale(container.labels.get(RUN_LABEL, ""))
            return Verdict.STALE if stale else Verdict.FOREIGN
        own = self._own_configs()
        mounts_mine = any(
            src in own or _resolved(src) in own for src in container.mount_sources if src
        )
        if container.name == LEGACY_NAME and mounts_mine:
            return Verdict.MINE
        return Verdict.FOREIGN

    def mine(self) -> list[str]:
        """The names of this installation's collector containers, removing nothing."""
        return [c.name for c in list_collectors() if self.classify(c) is Verdict.MINE]

    def claim_slot(self) -> None:
        """Clear the host's collector slot for this installation's collector.

        Raises:
            TelemetryError: A running collector that is not this installation's
                holds the slot; nothing was removed.
        """
        candidates = list_collectors()
        verdicts = [(c, self.classify(c)) for c in candidates]
        for container, verdict in verdicts:
            if verdict is Verdict.FOREIGN and container.running:
                raise TelemetryError(self._refusal(container))
        for container, verdict in verdicts:
            if verdict is Verdict.MINE:
                self._remove(container)
            elif verdict is Verdict.STALE:
                self._remove(container)
                logger.warning(
                    "gnmic_stale_collector_removed",
                    container=container.name,
                    owner_user=container.labels.get(USER_LABEL),
                )

    def stop(self) -> list[str]:
        """Remove this installation's collector containers; another's stay.

        Returns:
            The names removed, empty when none was running.
        """
        removed = []
        for container in list_collectors():
            if self.classify(container) is Verdict.MINE:
                self._remove(container)
                removed.append(container.name)
        if removed:
            logger.info("gnmic_stopped", containers=removed)
        return removed

    def _remove(self, container: CollectorContainer) -> None:
        result = _docker(["rm", "-f", container.id or container.name])
        if result.returncode != 0:
            raise TelemetryError(
                f"Could not remove gNMI collector container '{container.name}': "
                f"{result.stderr.strip()}"
            )

    def _refusal(self, container: CollectorContainer) -> str:
        user = container.labels.get(USER_LABEL)
        if self.identity.label_owner(container.labels) is LabelOwner.OTHER:
            owner = (
                f"started by user {user} from another FabricGym installation, "
                "for a run that is still in progress or not recorded"
            )
        else:
            owner = "not started by this installation"
        return (
            f"The gNMI collector container '{container.name}' is running, {owner}. "
            f"The managed collector listens on host port {SLOT_PORT}, so one runs per "
            "host, and starting this installation's would cut off that one's telemetry. "
            "Wait until it stops, or ask whoever runs it to stop it; FabricGym does not "
            "remove a collector it did not start."
        )
