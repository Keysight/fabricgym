"""Version rules and the run pin (docs/site/contributing/design/installation.md#versions)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal

from packaging.version import InvalidVersion, Version

from fabricgym._config.installation.errors import InstallationError

PINNED_ENV: Final = "FABRICGYM_PINNED_VERSION"


class InstallationTooOldError(InstallationError):
    """A wheel older than the version that set the installation up; the message names both.

    Since: v1.0.0
    """


class VersionChangedError(InstallationError):
    """The installed version changed while a run was in progress."""


@dataclass(frozen=True)
class Verdict:
    """What to do about one component: ``message`` is set for ``refuse`` and ``warn``."""

    action: Literal["same", "refresh", "refuse", "warn"]
    message: str | None = None


def judge(
    component: str,
    recorded: str,
    running: str,
    *,
    editable: bool,
    recorded_fingerprint: str | None = None,
    running_fingerprint: str | None = None,
) -> Verdict:
    """Compare the recorded version with the running one for one package.

    An editable install at the same version refreshes when its payload fingerprint
    differs from the recorded one (a clone changes without a version bump); a wheel's
    payload is fixed by its version, so fingerprints are ignored.
    """
    try:
        recorded_v, running_v = Version(recorded), Version(running)
    except InvalidVersion as exc:
        raise InstallationError(
            f"Cannot compare {component} versions: recorded {recorded!r}, running {running!r} ({exc})."
        ) from exc
    if running_v > recorded_v:
        return Verdict("refresh")
    if running_v == recorded_v:
        if editable and recorded_fingerprint != running_fingerprint:
            return Verdict("refresh")
        return Verdict("same")
    if editable:
        return Verdict(
            "warn",
            f"WARNING: this is {component} {running} but the installation was set up by "
            f"{recorded}; behavior that looks wrong may come from that",
        )
    return Verdict(
        "refuse",
        f"This installation was set up by {component} {recorded}; this is {running}. "
        f"Upgrade {component}, or use another installation.",
    )


def pin_env(version: str) -> dict[str, str]:
    """Environment entries that hand a run's version to the processes it starts."""
    return {PINNED_ENV: version}


def verify_pin(running: str, environ: Mapping[str, str] | None = None) -> None:
    """Fail if a run pinned another version than the one now running; no pin, no check.

    The pin is the parent's ``fabricgym._version.__version__`` (read from the package
    metadata when the parent imported it) and ``running`` the metadata now, so both are
    the metadata's own string and an exact comparison is right; normalising them could
    hide a real change.
    """
    pinned = (os.environ if environ is None else environ).get(PINNED_ENV)
    if pinned is None or pinned == running:
        return
    raise VersionChangedError(
        f"fabricgym was upgraded during this run ({pinned} to {running}); stopping. "
        "Re-run to continue on the new version."
    )
