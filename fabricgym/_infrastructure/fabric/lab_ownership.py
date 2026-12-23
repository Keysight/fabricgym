"""Which containerlab labs on this host belong to this installation.

`cleanup fabric` without `-t` used to remove every containerlab container on
the host. It now removes only the labs this installation deployed, decided by
the rule in docs/site/contributing/design/installation.md#shared-host:

A container is **this installation's** when

1. its ``fabricgym.bootstrap`` label is this installation's resolved bootstrap
   directory (labs deployed since the renderer stamps the label), or
2. it has no ``fabricgym.bootstrap`` label and containerlab's own
   ``clab-topo-file`` label is a path under this installation's
   ``<bootstrap>/tmp/``, where every rendered topology file is written (labs
   deployed before the label existed; see ``owns_legacy_topo_file``).

Ownership is decided per lab (containerlab's ``containerlab`` label), not per
container: a lab whose containers disagree is not ours. Nothing here removes a
lab that is not ours, and nothing overrides that.

Listing reads ``docker ps`` and ``docker inspect`` only. The plan is built from
that listing and the deployed files, and executing it runs exactly its steps.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import structlog

from fabricgym._config.installation.identity import (
    BOOTSTRAP_LABEL,
    USER_LABEL,
    InstallationIdentity,
    LabelOwner,
)
from fabricgym._infrastructure.fabric.destroy_plan import DestroyStep

logger = structlog.get_logger(__name__)

LAB_LABEL = "containerlab"
TOPO_FILE_LABEL = "clab-topo-file"
_DOCKER_TIMEOUT = 30

Ownership = Literal["label", "topo-file"]


class DockerQueryError(RuntimeError):
    """Docker is installed but could not list the containers."""


class LabCleanupError(RuntimeError):
    """Removing one of this installation's labs failed."""


class ForeignLabError(RuntimeError):
    """A recorded lab's live containers are not this installation's; nothing was removed."""


@dataclass(frozen=True)
class ClabContainer:
    name: str
    labels: Mapping[str, str]

    @property
    def lab(self) -> str:
        return self.labels.get(LAB_LABEL, "")

    @property
    def topo_file(self) -> str | None:
        return self.labels.get(TOPO_FILE_LABEL) or None


def list_clab_containers(lab: str | None = None) -> list[ClabContainer]:
    """Every container labelled ``containerlab`` (or ``containerlab=<lab>``), running or not.

    No ``docker`` CLI means no containers. A ``docker`` that fails raises
    ``DockerQueryError``: an unreachable daemon is not an empty host.
    """
    selector = f"label={LAB_LABEL}" if lab is None else f"label={LAB_LABEL}={lab}"
    ps = _docker(["ps", "-a", "--filter", selector, "--format", "{{.ID}}"])
    if ps is None:
        return []
    ids = ps.split()
    if not ids:
        return []
    raw = _docker(["inspect", *ids], tolerate_partial=True) or "[]"
    try:
        entries = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise DockerQueryError(f"docker inspect printed something other than JSON: {exc}") from exc
    containers = []
    for entry in entries:
        labels = (entry.get("Config") or {}).get("Labels") or {}
        name = str(entry.get("Name") or entry.get("Id") or "").lstrip("/")
        containers.append(ClabContainer(name=name, labels=dict(labels)))
    return containers


def _docker(args: list[str], *, tolerate_partial: bool = False) -> str | None:
    """``docker <args>``'s stdout; None when there is no docker CLI."""
    try:
        result = subprocess.run(
            ["docker", *args], capture_output=True, text=True, timeout=_DOCKER_TIMEOUT
        )
    except FileNotFoundError:
        return None
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise DockerQueryError(f"docker {args[0]} failed: {exc}") from exc
    if result.returncode != 0 and not (tolerate_partial and result.stdout.strip()):
        # inspect exits 1 when a container vanished after ps; the rest still print.
        detail = (result.stderr or result.stdout or "").strip()
        raise DockerQueryError(f"docker {args[0]} failed (rc={result.returncode}): {detail}")
    return result.stdout


def owns_legacy_topo_file(identity: InstallationIdentity, topo_file: str) -> bool:
    """True when ``topo_file`` (a ``clab-topo-file`` label) is under ``<bootstrap>/tmp/``.

    The rule for labs deployed before FabricGym labelled them. containerlab
    writes ``clab-topo-file=<absolute path of the topology file>`` on every node,
    and in Docker mode FabricGym mounts the file's directory at the same absolute
    path, so the label holds the host path. Seen with containerlab 0.72 in
    Docker mode; the clab tier asserts it on every run
    (tests/clab/test_ownership_labels.py).
    """
    return identity.is_under(topo_file, "tmp")


def container_ownership(identity: InstallationIdentity, c: ClabContainer) -> Ownership | None:
    """How ``c`` is this installation's (``label`` or ``topo-file``), or None."""
    owner = identity.label_owner(c.labels)
    if owner is LabelOwner.MINE:
        return "label"
    if (
        owner is LabelOwner.UNLABELLED
        and c.topo_file
        and owns_legacy_topo_file(identity, c.topo_file)
    ):
        return "topo-file"
    return None


@dataclass(frozen=True)
class OwnedLab:
    lab: str
    ownership: Ownership
    topo_file: str
    containers: tuple[str, ...]


@dataclass(frozen=True)
class ForeignLab:
    """A lab that is not this installation's. Never names its owner's bootstrap path."""

    lab: str
    containers: tuple[str, ...]
    owner_user: str | None
    reason: str
    manual_command: str | None
    """``containerlab destroy -t <file>`` for a lab that is probably FabricGym's
    and probably this user's (another or a removed installation of theirs):
    printed for the user to run, never run here. None otherwise."""

    def to_json(self) -> dict[str, Any]:
        return {
            "lab": self.lab,
            "containers": len(self.containers),
            "owner_user": self.owner_user,
            "reason": self.reason,
            "manual_command": self.manual_command,
        }


def classify_labs(
    identity: InstallationIdentity, containers: Iterable[ClabContainer]
) -> tuple[list[OwnedLab], list[ForeignLab]]:
    """Split the host's labs into this installation's and everyone else's, by lab."""
    by_lab: dict[str, list[ClabContainer]] = {}
    for c in containers:
        by_lab.setdefault(c.lab, []).append(c)
    owned: list[OwnedLab] = []
    foreign: list[ForeignLab] = []
    for lab, members in sorted(by_lab.items()):
        names = tuple(sorted(c.name for c in members))
        kinds = [container_ownership(identity, c) for c in members]
        topo_files = {c.topo_file for c in members}
        mine = sum(k is not None for k in kinds)
        if mine == len(members) and len(topo_files) == 1 and None not in topo_files:
            ownership: Ownership = "label" if all(k == "label" for k in kinds) else "topo-file"
            owned.append(OwnedLab(lab, ownership, str(next(iter(topo_files))), names))
        elif mine:
            reason = (
                f"mixed ownership: {mine} of {len(members)} containers are this installation's"
                if mine < len(members)
                else "its containers name more than one topology file"
            )
            foreign.append(ForeignLab(lab, names, None, reason, None))
        else:
            foreign.append(_foreign(identity, lab, names, members))
    return owned, foreign


def _foreign(
    identity: InstallationIdentity, lab: str, names: tuple[str, ...], members: list[ClabContainer]
) -> ForeignLab:
    topo_files = {c.topo_file for c in members if c.topo_file}
    topo_file = next(iter(topo_files)) if len(topo_files) == 1 else None
    if any(BOOTSTRAP_LABEL in c.labels for c in members):
        users = {c.labels.get(USER_LABEL) for c in members}
        user = next(iter(users)) if len(users) == 1 else None
        command = _command_for(topo_file) if user is not None and user == identity.user else None
        return ForeignLab(lab, names, user, "labelled for another installation", command)
    if topo_file is not None and _in_some_bootstrap_tmp(topo_file):
        user = _file_owner(topo_file)
        if user is not None:
            mine = user == identity.user
        else:
            # Gone or unreadable: a removed or moved bootstrap directory of this
            # user's is the common case, and that lives under their home.
            mine = Path(topo_file).is_relative_to(Path.home())
        return ForeignLab(
            lab,
            names,
            user,
            "no FabricGym label; probably deployed by FabricGym from another or a removed "
            "installation",
            _command_for(topo_file) if mine else None,
        )
    return ForeignLab(lab, names, None, "not deployed by FabricGym", None)


def _command_for(topo_file: str | None) -> str | None:
    return f"containerlab destroy -t {topo_file}" if topo_file else None


def _in_some_bootstrap_tmp(topo_file: str) -> bool:
    parts = Path(topo_file).parts
    return any(a == ".fabricgym" and b == "tmp" for a, b in zip(parts, parts[1:], strict=False))


def _file_owner(path: str) -> str | None:
    try:
        import pwd

        return pwd.getpwuid(os.stat(path).st_uid).pw_name
    except (OSError, KeyError, ImportError):
        return None


def _same_file(a: str | Path, b: str | Path) -> bool:
    def spellings(p: str | Path) -> set[str]:
        absolute = os.path.abspath(os.path.expanduser(p))
        return {absolute, os.path.realpath(absolute)}

    return bool(spellings(a) & spellings(b))


def verify_lab_owner(identity: InstallationIdentity, lab: str) -> None:
    """Raise ``ForeignLabError`` when lab ``lab`` is running and is not ours.

    ``containerlab destroy -t`` selects containers by the lab name in the file,
    and that name is the fabric's, so an old deployed file could otherwise
    destroy a same-named lab someone else deployed since. No live containers
    passes: there is nothing of anyone's to remove.
    """
    containers = list_clab_containers(lab)
    if not containers:
        return
    owned, foreign = classify_labs(identity, containers)
    if owned:
        return
    [other] = foreign
    owner = f"user {other.owner_user}" if other.owner_user else "owner unknown"
    message = (
        f"Lab '{lab}' is running, but its containers are not this installation's "
        f"({other.reason}; {owner}). Nothing was removed and the deployed file is "
        "left as it is."
    )
    if other.manual_command:
        message += f" If the lab is yours, remove it with: {other.manual_command}"
    raise ForeignLabError(message)


@dataclass(frozen=True)
class LabCleanup:
    """One owned lab and the steps that remove it, each with what it acts on."""

    lab: OwnedLab
    deployed_files: tuple[Path, ...]
    planned: tuple[tuple[DestroyStep, Any], ...] = field(repr=False)

    @property
    def steps(self) -> tuple[DestroyStep, ...]:
        return tuple(step for step, _ in self.planned)

    def to_json(self, display: Callable[[Path], str] = str) -> dict[str, Any]:
        return {
            "lab": self.lab.lab,
            "ownership": self.lab.ownership,
            "topo_file": self.lab.topo_file,
            "containers": list(self.lab.containers),
            "deployed_files": [display(p) for p in self.deployed_files],
            "steps": [s.to_json() for s in self.steps],
        }


@dataclass(frozen=True)
class InstallationCleanupPlan:
    bootstrap_dir: Path
    labs: tuple[LabCleanup, ...]
    not_ours: tuple[ForeignLab, ...]

    def to_json(self, display: Callable[[Path], str] = str) -> dict[str, Any]:
        return {
            "scope": "installation",
            "bootstrap_dir": str(self.bootstrap_dir),
            "labs": [lab.to_json(display) for lab in self.labs],
            "not_ours": [f.to_json() for f in self.not_ours],
        }


def matching_deployed_files(topo_file: str, candidates: Iterable[Path]) -> tuple[Path, ...]:
    """The candidates that record ``topo_file`` and are not yet marked destroyed."""
    from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

    matches = []
    for path in candidates:
        try:
            deployed = DeployedTopology.load_yaml(path)
        except Exception:  # noqa: BLE001 - an unreadable file is not this lab's record
            logger.debug("deployed_file_unreadable", path=str(path))
            continue
        if deployed.state == DeploymentState.DESTROYED:
            continue
        recorded = (deployed.platform_stash.get("containerlab") or {}).get("topo_file")
        if recorded and _same_file(recorded, topo_file):
            matches.append(path)
    return tuple(matches)


def plan_installation_cleanup(
    identity: InstallationIdentity,
    deployed_candidates: Iterable[Path],
    *,
    display: Callable[[Path], str] = str,
) -> InstallationCleanupPlan:
    """What removing this installation's labs will do. Reads Docker and local files only."""
    owned, foreign = classify_labs(identity, list_clab_containers())
    candidates = list(deployed_candidates)
    labs = []
    for lab in owned:
        files = matching_deployed_files(lab.topo_file, candidates)
        planned: list[tuple[DestroyStep, Any]] = [_removal_step(lab)]
        planned += [
            (
                DestroyStep(
                    node=None, action="mark-destroyed", summary=f"Marks {display(p)} destroyed."
                ),
                p,
            )
            for p in files
        ]
        labs.append(LabCleanup(lab, files, tuple(planned)))
    return InstallationCleanupPlan(identity.bootstrap_dir, tuple(labs), tuple(foreign))


def _removal_step(lab: OwnedLab) -> tuple[DestroyStep, Any]:
    names = ", ".join(lab.containers)
    if Path(lab.topo_file).is_file():
        return (
            DestroyStep(
                node=None,
                action="remove-lab",
                summary=(
                    f"Removes containerlab lab '{lab.lab}' and its containers ({names}) "
                    f"with `containerlab destroy -t {lab.topo_file}`."
                ),
            ),
            lab.topo_file,
        )
    return (
        DestroyStep(
            node=None,
            action="remove-containers",
            summary=(
                f"The topology file {lab.topo_file} is gone, so removes lab '{lab.lab}''s "
                f"containers ({names}) with `docker rm -f`; containerlab's lab directory "
                "and host entries, if any, stay."
            ),
        ),
        lab.containers,
    )


def execute_lab_cleanup(
    lab: LabCleanup, *, mark_destroyed: Callable[[Path], None]
) -> list[DestroyStep]:
    """Run ``lab``'s planned steps in order; raise ``LabCleanupError`` at the first failure."""
    executed = []
    for step, arg in lab.planned:
        _execute_step(step, arg, mark_destroyed=mark_destroyed)
        executed.append(step)
    return executed


def _execute_step(step: DestroyStep, arg: Any, *, mark_destroyed: Callable[[Path], None]) -> None:
    if step.action == "remove-lab":
        from fabricgym._infrastructure.fabric.containerlab_deployer import run_containerlab

        try:
            result = run_containerlab(["destroy", "-t", arg], topo_file=arg, timeout=120)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            raise LabCleanupError(f"containerlab destroy -t {arg} failed: {exc}") from exc
        if result.returncode != 0:
            raise LabCleanupError(
                f"containerlab destroy -t {arg} failed (rc={result.returncode}): "
                f"{(result.stderr or '').strip()}"
            )
    elif step.action == "remove-containers":
        try:
            result = subprocess.run(
                ["docker", "rm", "-f", *arg], capture_output=True, text=True, timeout=120
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise LabCleanupError(f"docker rm -f failed: {exc}") from exc
        if result.returncode != 0:
            raise LabCleanupError(
                f"docker rm -f failed (rc={result.returncode}): {(result.stderr or '').strip()}"
            )
    elif step.action == "mark-destroyed":
        mark_destroyed(arg)
    else:  # pragma: no cover - the planner makes only the actions above
        raise LabCleanupError(f"unexpected cleanup step {step.action!r}")
