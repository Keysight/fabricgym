"""Pids read back from files FabricGym wrote, checked before anything signals them."""

from __future__ import annotations


def is_signallable(pid: object) -> bool:
    """True for a positive integer pid.

    ``os.kill(0, sig)`` signals the caller's whole process group and
    ``os.kill(-1, sig)`` every process the user owns, so a pid file or state
    entry holding 0 or a negative number must never reach ``os.kill``.
    """
    return isinstance(pid, int) and not isinstance(pid, bool) and pid > 0


def parse_pid(text: str) -> int:
    """The pid in a pid file's text.

    Raises:
        ValueError: The text is not a positive integer, so callers treat it as
            the garbled file they already handle.
    """
    pid = int(text.strip())
    if not is_signallable(pid):
        raise ValueError(f"not a process id: {pid}")
    return pid
