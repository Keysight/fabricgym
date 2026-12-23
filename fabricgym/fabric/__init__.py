"""Topologies, credentials, executors, drift (harness embedders).

Canonical import style: ``from fabricgym import fabric``.

For code that works on a fabric the CLI has already built and deployed,
such as a test harness that runs its own traffic. A fabric exists here in
two records, each a YAML file under ``fabric/``:

- A [`BoundTopology`][fabricgym.fabric.BoundTopology]
  (``fabric/bound/``, written by ``fabricgym fabric build``) is the design
  bound to a site: every node, port and link as intended, with a content
  hash.
- A [`DeployedTopology`][fabricgym.fabric.DeployedTopology]
  (``fabric/deployed/``, written by ``fabricgym fabric deploy``) is what
  deploy produced: reported hostnames, how to reach each node, allocated
  addresses, and a [`DeploymentState`][fabricgym.fabric.DeploymentState].
  It is what ``trials.run()`` and a workload runner are handed.

Reaching the devices takes a
[`CredentialStore`][fabricgym.fabric.CredentialStore], a YAML file of
named credentials that topologies and site files refer to by name.
[`node_executors`][fabricgym.fabric.node_executors] opens an SSH
executor and a NOS adapter per node and closes them all on exit;
[`verify_drift`][fabricgym.fabric.verify_drift] checks the live lab
against the bound topology before anything runs and raises
[`DriftError`][fabricgym.fabric.DriftError] if they disagree. Topology
template plugins have their own namespace,
[`fabricgym.fabric.templates`][fabricgym.fabric.templates].
"""

from importlib import import_module
from typing import TYPE_CHECKING

from fabricgym._lazy import ExportMap, lazy_exports

_BOUND = "fabricgym._domain.fabric.bound"
_DEPLOYED = "fabricgym._domain.fabric.deployed"
_CREDS = "fabricgym._domain.fabric.credentials"
_DESIRED = "fabricgym._domain.fabric.desired"
_INFRA = "fabricgym._infrastructure.fabric"

_EXPORTS: ExportMap = {
    "BoundInterface": _BOUND,
    "BoundLink": _BOUND,
    "BoundNode": _BOUND,
    "BoundTopology": _BOUND,
    "DeclaredAddressing": _DEPLOYED,
    "DeclaredLinkAddress": _DEPLOYED,
    "DeclaredSvi": _DEPLOYED,
    "DeployedInterface": _DEPLOYED,
    "DeployedLink": _DEPLOYED,
    "DeployedNode": _DEPLOYED,
    "DeployedTopology": _DEPLOYED,
    "DeploymentState": _DEPLOYED,
    "ExecutorConfig": _DEPLOYED,
    "Credential": _CREDS,
    "CredentialStore": _CREDS,
    "GnmiMtlsCredential": _CREDS,
    "PasswordCredential": _CREDS,
    "SSHAgentCredential": _CREDS,
    "SSHKeyCredential": _CREDS,
    "GnmiConfig": "fabricgym._domain.fabric.gnmi",
    "GnmiTlsMode": "fabricgym._domain.fabric.gnmi",
    "NodeRole": "fabricgym._domain.fabric.graph",
    "FabricError": "fabricgym._domain.fabric.errors",
    "node_executors": "fabricgym._application.fabric_facade",
    "verify_drift": "fabricgym._application.fabric_facade",
    "DriftError": "fabricgym._infrastructure.fabric.drift_checker",
    "ManagedSSHExecutor": "fabricgym._infrastructure.fabric.managed_ssh",
    "open_ssh_session": "fabricgym._infrastructure.fabric.managed_ssh",
    "require_ssh": "fabricgym._infrastructure.fabric.managed_ssh",
    "NOSAdapter": "fabricgym._infrastructure.fabric.nos_adapter",
    "DesiredBundle": _DESIRED,
    "DesiredInterface": _DESIRED,
    "DesiredQos": _DESIRED,
    "DesiredCounterPoll": _DESIRED,
    "DesiredSvi": _DESIRED,
    "DesiredVlanMember": _DESIRED,
    "LiveBundle": _DESIRED,
    "LiveNodeState": _DESIRED,
    "LiveRouterInterface": _DESIRED,
    "MergeOp": _DESIRED,
    "MergeTable": _DESIRED,
    "NodeDesiredState": _DESIRED,
    "StateConflict": _DESIRED,
    "StateDiff": _DESIRED,
    "BgpIdentity": f"{_INFRA}.nos_adapter",
    "BgpdUnreachable": f"{_INFRA}.nos_adapter",
    "NotSupportedByDriver": f"{_INFRA}.nos_adapter",
    "MergeCommandPlan": f"{_INFRA}.nos_adapter",
    "NodeSession": f"{_INFRA}.nos_adapter",
    "PeerInfo": f"{_INFRA}.nos_adapter",
    "AdminChange": f"{_INFRA}.switch_reads",
    "BgpSession": f"{_INFRA}.switch_reads",
    "CounterPollIntervals": f"{_INFRA}.switch_reads",
    "EcnMarking": f"{_INFRA}.switch_reads",
    "NtpStatus": f"{_INFRA}.switch_reads",
    "OctetReading": f"{_INFRA}.switch_reads",
    "PortMtu": f"{_INFRA}.switch_reads",
    "PortState": f"{_INFRA}.switch_reads",
    "RoutingSummary": f"{_INFRA}.switch_reads",
    "SwitchReadsDefault": f"{_INFRA}.switch_reads",
    "node_driver": "fabricgym._application.fabric_facade",
    "AttestationResult": f"{_INFRA}.attestation",
    "attest_full": f"{_INFRA}.attestation",
    "port_number": f"{_INFRA}.desired_state",
    "sort_ports": f"{_INFRA}.desired_state",
    "resolve_bundles": f"{_INFRA}.bundles",
    "parse_lldpctl_json": f"{_INFRA}.lldp_parser",
    "ClabImportRule": f"{_INFRA}.nos_registry",
    "DriverCapabilities": f"{_INFRA}.nos_registry",
    "NosDefinition": f"{_INFRA}.nos_registry",
    "ProfileRow": f"{_INFRA}.nos_registry",
    "UnknownNosKind": f"{_INFRA}.nos_registry",
    "package_kind_mappings": f"{_INFRA}.nos_registry",
    "package_shipped_files": f"{_INFRA}.nos_registry",
}
__all__ = sorted([*_EXPORTS, "templates"])
_exports_getattr, _exports_dir = lazy_exports(globals(), _EXPORTS)


def __getattr__(name: str):
    if name == "templates":
        value = import_module("fabricgym.fabric.templates")
        globals()[name] = value  # cache for subsequent access
        return value
    return _exports_getattr(name)


def __dir__() -> list[str]:
    return sorted(set(_exports_dir()) | {"templates"})


if TYPE_CHECKING:
    from fabricgym._application.fabric_facade import (  # noqa: F401
        node_driver,
        node_executors,
        verify_drift,
    )
    from fabricgym._domain.fabric.bound import (  # noqa: F401
        BoundInterface,
        BoundLink,
        BoundNode,
        BoundTopology,
    )
    from fabricgym._domain.fabric.credentials import (  # noqa: F401
        Credential,
        CredentialStore,
        GnmiMtlsCredential,
        PasswordCredential,
        SSHAgentCredential,
        SSHKeyCredential,
    )
    from fabricgym._domain.fabric.deployed import (  # noqa: F401
        DeclaredAddressing,
        DeclaredLinkAddress,
        DeclaredSvi,
        DeployedInterface,
        DeployedLink,
        DeployedNode,
        DeployedTopology,
        DeploymentState,
        ExecutorConfig,
    )
    from fabricgym._domain.fabric.desired import (  # noqa: F401
        DesiredBundle,
        DesiredCounterPoll,
        DesiredInterface,
        DesiredQos,
        DesiredSvi,
        DesiredVlanMember,
        LiveBundle,
        LiveNodeState,
        LiveRouterInterface,
        MergeOp,
        MergeTable,
        NodeDesiredState,
        StateConflict,
        StateDiff,
    )
    from fabricgym._domain.fabric.errors import FabricError  # noqa: F401
    from fabricgym._domain.fabric.gnmi import (  # noqa: F401
        GnmiConfig,
        GnmiTlsMode,
    )
    from fabricgym._domain.fabric.graph import NodeRole  # noqa: F401
    from fabricgym._infrastructure.fabric.attestation import (  # noqa: F401
        AttestationResult,
        attest_full,
    )
    from fabricgym._infrastructure.fabric.bundles import resolve_bundles  # noqa: F401
    from fabricgym._infrastructure.fabric.desired_state import (  # noqa: F401
        port_number,
        sort_ports,
    )
    from fabricgym._infrastructure.fabric.drift_checker import DriftError  # noqa: F401
    from fabricgym._infrastructure.fabric.lldp_parser import parse_lldpctl_json  # noqa: F401
    from fabricgym._infrastructure.fabric.managed_ssh import (  # noqa: F401
        ManagedSSHExecutor,
        open_ssh_session,
        require_ssh,
    )
    from fabricgym._infrastructure.fabric.nos_adapter import (  # noqa: F401
        BgpdUnreachable,
        BgpIdentity,
        MergeCommandPlan,
        NodeSession,
        NOSAdapter,  # noqa: F401
        NotSupportedByDriver,
        PeerInfo,
    )
    from fabricgym._infrastructure.fabric.nos_registry import (  # noqa: F401
        ClabImportRule,
        DriverCapabilities,
        NosDefinition,
        ProfileRow,
        UnknownNosKind,
        package_kind_mappings,
        package_shipped_files,
    )
    from fabricgym._infrastructure.fabric.switch_reads import (  # noqa: F401
        AdminChange,
        BgpSession,
        CounterPollIntervals,
        EcnMarking,
        NtpStatus,
        OctetReading,
        PortMtu,
        PortState,
        RoutingSummary,
        SwitchReadsDefault,
    )
