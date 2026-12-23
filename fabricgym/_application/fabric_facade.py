"""Sanctioned application-layer entry points for node executors and drift checks."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from fabricgym._application.fabric_resolver import load_platform_mapping
from fabricgym._config.fabric_paths import load_fabric_paths
from fabricgym._infrastructure.fabric.containerlab_deployer import clab_ssh_credential
from fabricgym._infrastructure.fabric.drift_checker import DriftChecker
from fabricgym._infrastructure.fabric.physical_deployer import (
    build_node_executors,
    open_driver_session,
    open_node_session,
)

if TYPE_CHECKING:
    from fabricgym._domain.fabric.bound import BoundTopology
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.fabric.deployed import DeployedTopology
    from fabricgym._infrastructure.fabric.addressing import AddressPlan
    from fabricgym._infrastructure.fabric.managed_ssh import ManagedSSHExecutor
    from fabricgym._infrastructure.fabric.nos_adapter import NodeSession, NOSAdapter

logger = structlog.get_logger(__name__)


def _close_all(executors: dict[str, "ManagedSSHExecutor"]) -> list[Exception]:
    """Close every executor even if some raise; return the ones that did.

    A dead SSH connection's ``close()`` raising during teardown is not
    exotic -- stopping at the first failure would leak every executor after
    it, so this always visits all of them.
    """
    errors: list[Exception] = []
    for name, executor in executors.items():
        try:
            executor.close()
        except Exception as exc:  # noqa: BLE001 -- teardown must reach every executor
            logger.warning("executor_close_failed", node=name, error=str(exc))
            errors.append(exc)
    return errors


@contextmanager
def node_executors(
    bound: "BoundTopology", credential_store: "CredentialStore"
) -> Iterator[tuple[dict[str, "ManagedSSHExecutor"], dict[str, "NOSAdapter"]]]:
    """Per-node SSH executors + NOS adapters, with guaranteed teardown.

    Yields `(executors, adapters)`, two dicts keyed by [BoundNode][] name:
    a [ManagedSSHExecutor][] that dials the node's `control_address` (else
    its `host`) with its credential, and the [NOSAdapter][] for its `kind`.
    Nodes of kind 'ixos' get neither, since fabricgym never logs in to a
    traffic-generator chassis. Every executor is closed on exit. If the body
    raised, close failures are only logged so they cannot hide its error;
    otherwise they are raised together as an `ExceptionGroup`.

    This is the entry point for a test harness that drives real devices
    itself; pass the result to [verify_drift][fabricgym.fabric.verify_drift]
    or call the adapters directly.

    Args:
        bound: Topology whose nodes to connect to. Every non-ixos node needs
            a `host` and a `credential_ref`.
        credential_store: Store that resolves each node's `credential_ref`.

    Raises:
        ValueError: If a node has no `host`, its `credential_ref` is missing
            from the store, or it names a gNMI-only credential.

    Example:
        ```python {.illustrative}
        from pathlib import Path

        from fabricgym import fabric

        bound = fabric.BoundTopology.load_yaml(Path("fabric/bound/lab@site.yaml"))
        store = fabric.CredentialStore.load_yaml(Path("fabric/credentials/lab.yaml"))
        with fabric.node_executors(bound, store) as (executors, adapters):
            hostnames = fabric.verify_drift(bound, executors, adapters)
        ```

    Since: v1.0.0
    """
    executors, adapters = build_node_executors(bound, credential_store)
    try:
        yield executors, adapters
    except BaseException:
        # The body already failed -- close-failures are logged above, not
        # raised, so a teardown hiccup here can never replace/mask the
        # exception the body is propagating.
        _close_all(executors)
        raise
    else:
        close_errors = _close_all(executors)
        if close_errors:
            raise ExceptionGroup("executor teardown failures", close_errors)


@contextmanager
def node_driver(
    topology: "DeployedTopology",
    node: str,
    credentials: "CredentialStore",
    *,
    read_dirs: "list[Path] | None" = None,
) -> Iterator[tuple["NOSAdapter", "NodeSession"]]:
    """Open one node's session through its driver, and close it on exit.

    Yields `(driver, session)`: the [NOSAdapter][] for the node's `kind` and a
    [NodeSession][] it opened, ready to pass to the driver's switch reads
    such as `oper_state` or `tx_octets`. The node is dialled at its
    `control_address` (else the executor's `host`) with the credential its
    executor names, in the executor's management VRF, the same way
    [node_executors][fabricgym.fabric.node_executors] does it. The session
    closes when the block ends, also when it raised; the body's error then
    wins over a failed close.

    A node on containerlab has no credential in the store. When its kind's
    mapping in the topology's platform file is reached over SSH (a VM
    image), the login that mapping ships with is used and `credentials` is
    not consulted. A containerlab node configured by `exec` has no driver
    session and is refused.

    Args:
        topology: The deployed topology the node belongs to.
        node: Name of the node to open.
        credentials: Store that resolves the node's credential.
        read_dirs: Directories to find the platform file in, for a
            containerlab node; None (the default) uses the configured
            fabric directories.

    Raises:
        ValueError: If `node` is not in the topology; the node is of kind
            `ixos` (a traffic-generator chassis fabricgym never logs in to);
            it is a containerlab node configured by `exec`, or one whose kind
            has no mapping or no login in its platform file; it has no
            control address; its credential is missing from the store or is
            a gNMI-only credential; or the NOS plugin serving its kind has no
            driver.
        FabricNameNotFound: If a containerlab node's platform file is in none
            of `read_dirs`.
        UnknownNosKind: If no installed NOS plugin serves the node's kind
            (a `ValueError` subclass).

    Example:
        ```python {.illustrative}
        from pathlib import Path

        from fabricgym import fabric

        topology = fabric.DeployedTopology.load_yaml(Path("fabric/deployed/lab.yaml"))
        store = fabric.CredentialStore.load_yaml(Path("fabric/credentials/lab.yaml"))
        with fabric.node_driver(topology, "leaf1", store) as (driver, session):
            states = driver.oper_state(session, ["Ethernet0"])
        ```

    Since: v1.0.0
    """
    by_name = {n.name: n for n in topology.nodes}
    if node not in by_name:
        raise ValueError(
            f"Topology '{topology.name}' has no node '{node}'; its nodes are: "
            f"{', '.join(sorted(by_name))}"
        )
    target = by_name[node]
    if target.executor.type == "ixos":
        raise ValueError(
            f"Node '{node}' (kind '{target.kind}') is a traffic-generator chassis "
            "fabricgym never logs in to; it has no switch driver session"
        )
    extra = target.executor.model_extra or {}
    host = target.control_address or str(extra.get("host", ""))
    if not host:
        raise ValueError(f"Node '{node}' has no control address to dial")
    if target.executor.type == "docker":
        mapping = load_platform_mapping(
            topology.platform, read_dirs or load_fabric_paths().fabric_dirs()
        ).kind_mappings.get(target.kind)
        if mapping is None:
            raise ValueError(
                f"Node '{node}' (kind '{target.kind}') has no kind mapping on platform "
                f"'{topology.platform}'"
            )
        if mapping.config_method != "ssh":
            raise ValueError(
                f"Node '{node}' (kind '{target.kind}') is a containerlab exec node; "
                "no driver session"
            )
        if mapping.ssh is None:
            raise ValueError(
                f"Node '{node}' (kind '{target.kind}') has config_method 'ssh' on platform "
                f"'{topology.platform}' but no `ssh:` block to log in with"
            )
        driver, session = open_driver_session(
            kind=target.kind, host=host, credential=clab_ssh_credential(mapping.ssh), vrf=None
        )
    else:
        driver, session = open_node_session(
            name=node,
            kind=target.kind,
            host=host,
            credential_ref=target.executor.credential_ref,
            vrf=extra.get("vrf"),
            credential_store=credentials,
        )
    try:
        yield driver, session
    except BaseException:
        try:
            session.close()
        except Exception as exc:  # noqa: BLE001 -- must not hide the body's error
            logger.warning("session_close_failed", node=node, error=str(exc))
        raise
    else:
        session.close()


def verify_drift(
    bound: "BoundTopology",
    executors: dict[str, "ManagedSSHExecutor"],
    adapters: dict[str, "NOSAdapter"],
    address_plan: "AddressPlan | None" = None,
) -> dict[str, str]:
    """Observed hostname per SSH-capable node; raises DriftError on drift.

    Checks that the live devices match the bound topology before anything
    is pushed: each device's reported hostname matches the first DNS label
    of its `host` (skipped when `host` is an IP), and every bound link
    shows up as an LLDP neighbor, seen from each end that has an executor.
    Links toward nodes whose profile sets `lldp_advisory` only warn. With
    *address_plan*, it also checks that switch-side link addresses match
    the plan. The checks run in that order, and the first that finds drift
    raises. Read-only.

    Args:
        bound: Topology describing the intended devices and cabling.
        executors: Per-node executors keyed by node name, as yielded by
            [node_executors][fabricgym.fabric.node_executors]. Nodes absent
            from it are skipped.
        adapters: Per-node NOS adapters, keyed the same way.
        address_plan: Address plan to check switch-side link IPs against;
            None (the default) skips the L3 check.

    Returns:
        The hostname each checked node reported, normalized to its first
        label and lowercased, keyed by node name.

    Raises:
        DriftError: If hostnames, LLDP neighbors or (when checked) IPs
            disagree with the bound topology; the message lists every
            mismatch the failing check found.

    Since: v1.0.0
    """
    return DriftChecker().verify(bound, executors, adapters, address_plan)
