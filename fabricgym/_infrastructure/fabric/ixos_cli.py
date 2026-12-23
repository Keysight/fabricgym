"""SSH helpers for the AresONE chassis CLI.

fabricgym treats AresONE as ``kind: ixos`` and normally never SSHes the
chassis at deploy time -- the traffic generator's own controller owns the
chassis at workload-run time. This
module is the narrow exception: at discover time we run two read-only
commands on the chassis ('show lldp-peer-info status' and 'show chassis
status') so we can flag the case where LLDP peer-info is disabled (and
discover would silently see nothing on the chassis side).

Optionally, the CLI also offers to flip it on via 'set lldp-peer-info
enabled', which triggers an IxServer restart on the chassis -- the
``wait_for_chassis_up`` helper polls until the chassis reports UP again.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import structlog

from fabricgym._domain.fabric.credentials import SSHCapableCredential
from fabricgym._domain.fabric.inventory import PhysicalInventory
from fabricgym._infrastructure.fabric.managed_ssh import ManagedSSHExecutor

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class ChassisCheck:
    """Result of checking one chassis's lldp-peer-info state."""

    chassis_tag: str
    host: str
    sibling_key: str
    enabled: bool | None  # True/False from CLI output, None if unparseable or unreachable
    error: str | None = None  # populated when the SSH probe itself failed
    # Resolved credential reference. Surfaced so callers don't have to
    # re-resolve from the inventory — necessary because `sibling_key`
    # may be a node_groups key (pre-expansion), which
    # `inventory.credentials_for()` can't look up.
    cred_ref: str | None = None


def check_lldp_peer_info(host: str, credential: SSHCapableCredential) -> bool | None:
    """SSH to *host* and run 'show lldp-peer-info status'.

    Returns ``True`` if the output mentions ``enabled``, ``False`` if it
    mentions ``disabled``, ``None`` if neither token is present (forward
    compat -- newer IxOS releases may reshape the message). Raises whatever
    the SSH layer raises on transport/auth failure.
    """
    executor = ManagedSSHExecutor(host=host, credential=credential)
    result = executor.execute_single("show lldp-peer-info status")
    text = (result.stdout or "").lower()
    if "enabled" in text:
        return True
    if "disabled" in text:
        return False
    logger.warning("ixos_lldp_peer_info_unparseable", host=host, stdout=text[:200])
    return None


def enable_lldp_peer_info(host: str, credential: SSHCapableCredential) -> None:
    """Run 'set lldp-peer-info enabled' on the chassis.

    The chassis prompts ``Are you sure you want to restart IxServer?
    [yes/NO]:`` before applying; there is no non-interactive flag, so we
    wait for that prompt to actually appear in the remote output (rather
    than eagerly pre-sending the answer, which is fragile against any
    stdin-flushing the chassis CLI might do) and only then send ``yes``.
    The chassis restarts IxServer as part of this change; recovery to
    ``Chassis status: READY`` has been observed at ~5–6 minutes on a
    lab AresONE. Callers should follow with
    :func:`wait_for_chassis_up`.

    Raises ``RuntimeError`` if the prompt doesn't appear or the chassis
    output doesn't confirm success.
    """
    executor = ManagedSSHExecutor(host=host, credential=credential)
    result = executor.execute_single_with_prompt(
        "set lldp-peer-info enabled",
        prompt_re=r"\[yes/NO\]:",
        response="yes",
        timeout=60,
    )
    if "successfully enabled" not in result.stdout.lower():
        raise RuntimeError(
            f"chassis did not confirm lldp-peer-info enable on {host}: "
            f"returncode={result.returncode} stdout={result.stdout[:200]!r}"
        )


def chassis_is_up(host: str, credential: SSHCapableCredential) -> bool:
    """Best-effort 'show chassis status'-based UP check.

    Returns True if the chassis CLI is reachable AND the status output
    contains ``status: ready`` (case-insensitive). During the IxServer
    restart the chassis returns ``Chassis status: BOOTING`` for several
    minutes before flipping to ``Chassis status: READY``. Any SSH error
    returns False so callers can retry; the polling loop in
    :func:`wait_for_chassis_up` swallows that until its budget expires.
    """
    try:
        executor = ManagedSSHExecutor(host=host, credential=credential)
        result = executor.execute_single("show chassis status")
    except Exception:
        return False
    return "status: ready" in (result.stdout or "").lower()


def wait_for_chassis_up(
    host: str,
    credential: SSHCapableCredential,
    *,
    timeout_s: float = 600.0,
    poll_interval_s: float = 10.0,
) -> bool:
    """Block until 'show chassis status' reports READY, or timeout.

    The IxServer restart triggered by ``enable_lldp_peer_info`` was
    observed to transition BOOTING→READY at ~300–350 s on a
    lab AresONE; the 600 s (10 min) default leaves comfortable headroom
    for slower hardware/variants. Returns ``True`` if the chassis came
    back READY in time, ``False`` on timeout.
    """
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if chassis_is_up(host, credential):
            return True
        time.sleep(poll_interval_s)
    return False


def precheck_inventory_chassis(
    inventory: PhysicalInventory,
    credentials: Any,
) -> list[ChassisCheck]:
    """Run the lldp-peer-info check once per distinct ixos chassis tag.

    Considers both expanded sibling nodes (``inventory.nodes``) and
    not-yet-expanded entries in ``inventory.node_groups`` so the
    preflight runs even on a fresh inventory whose groups are still
    templated (discover hasn't materialized them into nodes yet).

    Returns one :class:`ChassisCheck` per chassis. Missing credentials and
    SSH failures populate ``error`` and leave ``enabled`` as ``None``;
    callers decide policy (warn vs hard-fail).
    """
    # chassis_tag -> (sibling_key_for_display, host, cred_ref). cred_ref
    # is resolved up-front so we don't have to call inventory.credentials_for
    # later — that helper only handles `nodes`, not `node_groups`.
    seen: dict[str, tuple[str, str, str | None]] = {}

    for key, node in inventory.nodes.items():
        try:
            kind = inventory.kind_for(key)
        except ValueError:
            continue
        if kind != "ixos" or not node.chassis:
            continue
        try:
            cred_ref: str | None = inventory.credentials_for(key)
        except ValueError:
            cred_ref = None  # surface as error in the probe loop below
        seen.setdefault(node.chassis, (key, node.host, cred_ref))

    for group_key, group in inventory.node_groups.items():
        group_kind = group.kind if group.kind is not None else inventory.defaults.kind
        if group_kind != "ixos":
            continue
        chassis_tag = group.chassis or group_key
        if chassis_tag in seen:
            continue  # already covered by an explicit sibling node
        group_cred_ref = (
            group.credentials if group.credentials is not None else inventory.defaults.credentials
        )
        # group.host is the real connection target; group.sysname is the
        # LLDP system-name expansion writes into expanded nodes.
        seen[chassis_tag] = (group_key, group.host, group_cred_ref)

    results: list[ChassisCheck] = []
    for chassis_tag, (sibling_key, host, cred_ref) in seen.items():
        if cred_ref is None:
            results.append(
                ChassisCheck(
                    chassis_tag,
                    host,
                    sibling_key,
                    None,
                    error=f"no credentials configured for '{sibling_key}'",
                )
            )
            continue
        if cred_ref not in credentials:
            results.append(
                ChassisCheck(
                    chassis_tag,
                    host,
                    sibling_key,
                    None,
                    error=f"credential '{cred_ref}' not in store",
                    cred_ref=cred_ref,
                )
            )
            continue
        try:
            enabled = check_lldp_peer_info(host, credentials[cred_ref])
            results.append(ChassisCheck(chassis_tag, host, sibling_key, enabled, cred_ref=cred_ref))
        except Exception as exc:
            logger.warning(
                "ixos_lldp_peer_info_probe_failed",
                chassis=chassis_tag,
                host=host,
                error=str(exc),
            )
            results.append(
                ChassisCheck(
                    chassis_tag,
                    host,
                    sibling_key,
                    None,
                    error=str(exc),
                    cred_ref=cred_ref,
                )
            )
    return results
