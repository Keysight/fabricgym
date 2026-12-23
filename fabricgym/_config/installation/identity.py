"""The installation identity stamped on what FabricGym creates outside its own files.

Containers and Compose projects outlive the command that made them, and on a
shared host several installations (several users, or one user with two
bootstrap directories) create them side by side. Each installation marks its
own with labels, so cleanup and the managed collector can tell theirs from
anyone else's (docs/site/contributing/design/installation.md#lab-ownership).

The identity is the resolved bootstrap directory: it needs no new field in
``fabricgym.yaml``, and two installations never share one. ``id8``, the first
8 hex digits of its SHA-256, is the short form for names (``fabricgym-<id8>``).

Labels:

- ``fabricgym.bootstrap``: the resolved bootstrap directory (the owner test).
- ``fabricgym.user``: the login name, shown to other users instead of the path.
- ``fabricgym.installation``: ``id8``, for ``docker ps --filter``.
- ``fabricgym.component``: what the resource is, when one installation makes
  several kinds (``gnmi-collector``).
- ``fabricgym.run``: the run that made it, when one did (a marker path).

Resources made before these labels existed carry no ``fabricgym.bootstrap``;
each kind has its own legacy marker (containerlab's ``clab-topo-file``, a
collector's mount source), so ``label_owner`` answers ``UNLABELLED`` and leaves
that decision to the caller, which can use ``is_under`` against the path the
marker holds.
"""

from __future__ import annotations

import enum
import getpass
import hashlib
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

LABEL_PREFIX: Final = "fabricgym."
BOOTSTRAP_LABEL: Final = "fabricgym.bootstrap"
USER_LABEL: Final = "fabricgym.user"
INSTALLATION_LABEL: Final = "fabricgym.installation"
COMPONENT_LABEL: Final = "fabricgym.component"
RUN_LABEL: Final = "fabricgym.run"


class LabelOwner(enum.Enum):
    """Whose a resource is, by its ``fabricgym.bootstrap`` label alone."""

    MINE = "mine"
    OTHER = "other"
    UNLABELLED = "unlabelled"


def _resolved(path: Path) -> Path:
    try:
        return path.expanduser().resolve()
    except OSError:
        return Path(os.path.abspath(path.expanduser()))


def installation_id(bootstrap_dir: Path) -> str:
    """The first 8 hex digits of the SHA-256 of the resolved bootstrap directory."""
    return hashlib.sha256(str(_resolved(bootstrap_dir)).encode()).hexdigest()[:8]


def _login_name() -> str:
    try:
        return getpass.getuser()
    except (OSError, KeyError, ImportError):
        # No LOGNAME/USER and no passwd entry (a container's arbitrary uid).
        return str(os.getuid()) if hasattr(os, "getuid") else "unknown"


@dataclass(frozen=True)
class InstallationIdentity:
    """One installation, as the labels on its resources name it."""

    bootstrap_dir: Path
    """The resolved bootstrap directory."""
    user: str
    spelled_bootstrap_dir: Path | None = None
    """The bootstrap directory as discovery spelled it, symlinks not resolved."""

    @property
    def id8(self) -> str:
        return installation_id(self.bootstrap_dir)

    def labels(self, *, component: str | None = None, run: str | None = None) -> dict[str, str]:
        """The labels to stamp on a resource this installation creates."""
        labels = {
            BOOTSTRAP_LABEL: str(self.bootstrap_dir),
            USER_LABEL: self.user,
            INSTALLATION_LABEL: self.id8,
        }
        if component is not None:
            labels[COMPONENT_LABEL] = component
        if run is not None:
            labels[RUN_LABEL] = run
        return labels

    def docker_label_args(
        self, *, component: str | None = None, run: str | None = None
    ) -> list[str]:
        """``labels()`` as ``docker run`` arguments: ``--label k=v`` per label."""
        args: list[str] = []
        for key, value in self.labels(component=component, run=run).items():
            args += ["--label", f"{key}={value}"]
        return args

    def label_owner(self, labels: Mapping[str, str]) -> LabelOwner:
        """MINE or OTHER by ``fabricgym.bootstrap``; UNLABELLED when it is absent."""
        value = labels.get(BOOTSTRAP_LABEL)
        if not value:
            return LabelOwner.UNLABELLED
        return LabelOwner.MINE if value == str(self.bootstrap_dir) else LabelOwner.OTHER

    def is_under(self, path: str | os.PathLike[str], subdir: str = "") -> bool:
        """True when ``path`` lies inside ``<bootstrap>/<subdir>``.

        Compared against the bootstrap directory both as discovery spelled it and
        resolved, and with ``path`` both as given and resolved: a legacy marker
        holds whichever spelling the tool that wrote it saw.
        """
        roots = {self.bootstrap_dir / subdir}
        if self.spelled_bootstrap_dir is not None:
            roots.add(Path(os.path.abspath(self.spelled_bootstrap_dir)) / subdir)
        given = Path(os.path.abspath(Path(path).expanduser()))
        candidates = {given, _resolved(given)}
        return any(c.is_relative_to(root) for c in candidates for root in roots)


def identity_of(bootstrap_dir: Path, *, user: str | None = None) -> InstallationIdentity:
    """The identity of the installation at ``bootstrap_dir``."""
    return InstallationIdentity(
        bootstrap_dir=_resolved(bootstrap_dir),
        user=_login_name() if user is None else user,
        spelled_bootstrap_dir=Path(os.path.abspath(bootstrap_dir.expanduser())),
    )


def current_identity() -> InstallationIdentity:
    """The identity of the installation this process runs in."""
    from fabricgym._config.installation.api import current

    return identity_of(current().bootstrap_dir)
