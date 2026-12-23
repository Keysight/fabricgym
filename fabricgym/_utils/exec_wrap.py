"""Shared helper for wrapping commands with `sudo -n ip vrf exec <vrf>`.

Both `ManagedSSHExecutor` (fabric layer, used by drift-check + deploy) and
`SSHExecutor`/`LocalExecutor` (workloads layer, used by iperf3) need
to push commands into a per-NIC VRF on a shared-host fabric. Centralizing
the wrap shape here keeps the paths in lockstep and makes the sudo
invariants (e.g. `-n` to fail rather than prompt) testable in one place.
"""

from __future__ import annotations

import shlex


def wrap_with_vrf(command: str, vrf: str | None) -> str:
    """Return *command* wrapped to run in *vrf*'s routing context when set.

    When *vrf* is None or empty, returns *command* unchanged.

    Otherwise the command is wrapped as
    ``sudo -n ip vrf exec <vrf> sh -c <quoted-command>`` so that the
    *entire* command — including pipes, redirections, heredocs, ``cd``,
    and any other shell built-ins or compound statements — executes
    against the VRF's routing table. Using a plain prefix without
    ``sh -c`` would push only the first statement into the VRF; subsequent
    statements fall through to the outer shell, silently leaving the
    routing context.

    The ``-n`` flag on sudo is load-bearing: it makes sudo fail (rather
    than prompt) if no passwordless sudo entry exists for ``ip``, which
    surfaces misconfiguration as an SSH-level error instead of hanging
    the session.
    """
    if not vrf:
        return command
    return f"sudo -n ip vrf exec {vrf} sh -c {shlex.quote(command)}"


def wrap_with_isolation(command: str, vrf: str | None) -> str:
    """Wrap *command* with `ip vrf exec <vrf>` when *vrf* is set.

    Thin alias preserved as the public boundary between executors and the
    wrap implementation. Callers should use this rather than
    ``wrap_with_vrf`` directly so future isolation primitives can be added
    without a fan-out change.
    """
    return wrap_with_vrf(command, vrf)
