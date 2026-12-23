"""Errors raised by the installation library."""

from __future__ import annotations

NO_INSTALLATION_MESSAGE = (
    "No FabricGym installation found (looked for ./.fabricgym and ~/.fabricgym).\n"
    "Run: fabricgym setup"
)


class InstallationError(RuntimeError):
    """Base class for installation failures; the message says what to do.

    Since: v1.0.0
    """


class NoInstallationError(InstallationError):
    """No bootstrap directory holds an installation.

    With no argument the message is the standard two-line text; a flag or
    environment value that names no installation passes its own message.

    Since: v1.0.0
    """

    def __init__(self, message: str = NO_INSTALLATION_MESSAGE) -> None:
        super().__init__(message)
