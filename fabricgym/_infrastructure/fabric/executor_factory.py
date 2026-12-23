from __future__ import annotations

import socket

from fabricgym._domain.fabric.credentials import CredentialStore, GnmiMtlsCredential
from fabricgym._domain.fabric.deployed import ExecutorConfig
from fabricgym._infrastructure.workloads.executor import (
    DockerExecutor,
    LocalExecutor,
    SSHExecutor,
)

_LOCALHOST_LITERALS = frozenset({"localhost", "127.0.0.1", "::1"})


class ExecutorError(Exception):
    """Error creating or using an executor."""


def _is_local_host(host: str) -> bool:
    """Return True when *host* refers to the running machine.

    When the orchestrator runs on the same box as a node's executor target
    (e.g. fabricgym invoked on box0 against host endpoints whose control_address is
    box0 itself), SSH-to-self adds latency, sshd connection-rate ceilings,
    and CPU contention with the saturated NIC during traffic generation —
    all of which manifest as flaky timeouts mid-run. Detecting this case
    lets the factory route to ``LocalExecutor`` instead.

    Detection: literal localhost addresses, or ``host`` matching the
    machine's short hostname or FQDN (case-insensitive, by base label too,
    so ``box0`` matches ``box0.example.com`` and vice versa).
    """
    if not host:
        return False
    h = host.split("@", 1)[-1].lower()
    if h in _LOCALHOST_LITERALS:
        return True
    try:
        local_short = socket.gethostname().lower()
        local_fqdn = socket.getfqdn().lower()
    except Exception:
        return False
    if h in (local_short, local_fqdn):
        return True
    # Compare base labels so "box0" and "box0.example.com" match.
    return h.split(".", 1)[0] == local_short.split(".", 1)[0]


def create_executor(
    config: ExecutorConfig,
    credential_store: CredentialStore | None = None,
) -> DockerExecutor | LocalExecutor | SSHExecutor:
    extras = config.model_extra or {}
    if config.type == "ixos":
        raise ExecutorError(
            "Cannot create an executor for kind=ixos. The traffic generator's own "
            "controller owns AresONE chassis lifecycle at workload-run time; fabricgym does not push config to "
            "the chassis at deploy. Filter by node.kind != 'ixos' before calling "
            "create_executor, or consume the node via WorkloadEndpoint (Task 7/8)."
        )
    match config.type:
        case "docker":
            container_id = extras.get("container_id")
            if not container_id:
                raise ExecutorError("Docker executor requires 'container_id'")
            return DockerExecutor(container_id=container_id)
        case "ssh":
            host = extras.get("host")
            interface = extras.get("interface")
            vrf = extras.get("vrf")
            if not host:
                raise ExecutorError("SSH executor requires 'host'")
            # A host with no links (a hosts-only fabric) has no fabric interface:
            # the executor carries None, and whatever needs a fabric IP refuses
            # (get_ip, create_ranks). Never fall back to eth0:
            # it is the management interface, and fabric traffic must not leave on it.
            if _is_local_host(host):
                return LocalExecutor(interface=interface, vrf=vrf)
            cred = None
            if config.credential_ref:
                if credential_store is None:
                    raise ExecutorError(
                        f"SSH executor for '{host}' has credential_ref="
                        f"'{config.credential_ref}' but no CredentialStore was provided"
                    )
                if config.credential_ref not in credential_store:
                    raise ExecutorError(
                        f"credential_ref '{config.credential_ref}' not found in store; "
                        f"available: {sorted(credential_store.names())}"
                    )
                cred = credential_store[config.credential_ref]
                if isinstance(cred, GnmiMtlsCredential):
                    raise ExecutorError(
                        f"SSH executor for '{host}' has credential_ref="
                        f"'{config.credential_ref}' which is a gnmi_mtls credential; "
                        f"SSH requires a password, ssh_key, or ssh_agent credential"
                    )
            return SSHExecutor(
                ssh_host=host,
                interface=interface,
                vrf=vrf,
                credential=cred,
            )
        case _:
            raise ExecutorError(f"Unknown executor type: '{config.type}'")
