"""IxOSAdapter — Phase 1 stub for Keysight AresONE chassis.

The workload that drives the chassis handles port take/release ownership
and L1 mode configuration at workload-run time. fabricgym does not push any config to the chassis at deploy time.

This adapter exists so kind=ixos InventoryNodes are valid (the deployer
short-circuits on kind=ixos and never invokes most of these methods, but
the get_adapter() registry needs an entry to satisfy the protocol). See
docs/site/contributing/design/desired-state-deploy.md#scope.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fabricgym._domain.fabric.desired import LiveNodeState, MergeOp, NodeDesiredState, StateDiff
from fabricgym._infrastructure.fabric.nos_adapter import (
    MergeCommandPlan,
    NotSupportedByDriver,
    PeerInfo,
)
from fabricgym._infrastructure.fabric.nos_registry import (
    DriverCapabilities,
    NosDefinition,
    ProfileRow,
)
from fabricgym._infrastructure.fabric.switch_reads import SwitchReadsDefault

if TYPE_CHECKING:
    from fabricgym._domain.fabric.credentials import Credential
    from fabricgym._infrastructure.fabric.attestation import AttestationResult
    from fabricgym._infrastructure.fabric.nos_adapter import NodeSession


class IxOSAdapter(SwitchReadsDefault):
    """Adapter for kind=ixos, which fabricgym does not configure. The
    PhysicalPlatformDeployer skips discovery and session creation for these
    nodes, and every method but `open_session` is a no-op; this class exists
    so get_adapter("ixos") doesn't raise."""

    capabilities = DriverCapabilities()

    def open_session(self, *, host: str, credential: Credential, vrf: str | None) -> NodeSession:
        """Open an SSH session; it connects on first use. Refuses a non-SSH credential."""
        from fabricgym._infrastructure.fabric.managed_ssh import open_ssh_session

        return open_ssh_session("ixos", host=host, credential=credential, vrf=vrf)

    def detect_version(self, executor: Any) -> str:
        return "26.1.0"

    def validate_version(self, detected: str, expected: str) -> list[str]:
        return []

    def discover_interfaces(self, executor: Any) -> list[dict]:
        return []

    def discover_all_interface_l3(self, executor: Any) -> dict[str, tuple[str, int]]:
        return {}

    def capture_interface_config(self, executor: Any, interface: str) -> dict:
        return {}

    def capture_global_config(self, executor: Any) -> dict:
        return {}

    def discover_peer_topology(self, executor: Any) -> dict[str, PeerInfo]:
        return {}

    def discover_port_aliases(self, executor: Any) -> dict[str, str]:
        return {}

    def discover_bgp_identity(self, executor: Any) -> Any:
        return None

    def wrap_session(self, commands: list[str]) -> list[str]:
        return commands

    def save_command(self) -> str | None:
        return None

    def fetch_config_snapshot(self, executor: Any) -> dict:
        raise NotImplementedError(
            "ixos nodes are read-only; the traffic generator's controller owns the chassis"
        )

    def discover_desired_scope(self, executor: Any, desired: NodeDesiredState) -> LiveNodeState:
        raise NotImplementedError(
            "ixos nodes are read-only; the traffic generator's controller owns the chassis"
        )

    def plan_merge_commands(self, diff: StateDiff, desired: NodeDesiredState) -> MergeCommandPlan:
        raise NotImplementedError(
            "ixos nodes are read-only; the traffic generator's controller owns the chassis"
        )

    def plan_batches(self, plan: MergeCommandPlan) -> list[list[str]]:
        raise NotImplementedError(
            "ixos nodes are read-only; the traffic generator's controller owns the chassis"
        )

    def apply_plan(self, session: Any, plan: MergeCommandPlan) -> None:
        raise NotImplementedError(
            "ixos nodes are read-only; the traffic generator's controller owns the chassis"
        )

    def apply_replace(self, session: Any, document: dict[str, Any]) -> None:
        raise NotSupportedByDriver("apply_replace")

    def render_replace_config(self, baseline: dict, desired: NodeDesiredState) -> dict:
        raise NotImplementedError(
            "ixos nodes are read-only; the traffic generator's controller owns the chassis"
        )

    def generate_teardown_commands(
        self, applied_ops: list[MergeOp], baseline: dict
    ) -> MergeCommandPlan:
        raise NotImplementedError(
            "ixos nodes are read-only; the traffic generator's controller owns the chassis"
        )

    def bundle_problems(self, executor: Any, bundles: dict[str, list[str]]) -> list[str]:
        """The chassis gets no bundles from deploy."""
        return []

    def bundle_name(self, members: list[str]) -> str:
        raise NotSupportedByDriver("bundle_name")

    def next_bundle_name(self, default: str, taken: set[str]) -> str:
        raise NotSupportedByDriver("next_bundle_name")

    def scoped_diff(
        self, baseline: dict[str, Any], post: dict[str, Any], desired: NodeDesiredState
    ) -> tuple[list[str], list[str]]:
        raise NotSupportedByDriver("scoped_diff")

    def attest_owned(
        self, post: dict[str, Any], target: dict[str, Any], desired: NodeDesiredState
    ) -> AttestationResult:
        raise NotSupportedByDriver("attest_owned")

    def scope_from_snapshot(
        self, snapshot: dict[str, Any], desired: NodeDesiredState
    ) -> LiveNodeState:
        raise NotSupportedByDriver("scope_from_snapshot")

    def owned_snapshot_keys(self, desired: NodeDesiredState) -> set[str]:
        raise NotSupportedByDriver("owned_snapshot_keys")

    def qos_overlay(self, desired: NodeDesiredState) -> dict[str, dict[str, Any]] | None:
        return None

    def counter_poll_overlay(self, desired: NodeDesiredState) -> dict[str, dict[str, Any]] | None:
        return None

    def discover_hostname(self, session: Any) -> str:
        raise NotSupportedByDriver("discover_hostname")

    def counters_present(self, executor: Any, ports: list[str]) -> bool:
        raise NotImplementedError(
            "ixos nodes are read-only; the traffic generator's controller owns the chassis"
        )


IXOS_DEFINITION = NosDefinition(
    vendor="fabricgym",
    name="ixos",
    kind="ixos",
    nos_names=frozenset({"keysight-aresone"}),
    profile_rows=(ProfileRow("keysight-aresone", "host", frozenset(), "keysight-aresone-host"),),
    driver=IxOSAdapter,
    kind_mappings={"physical": {"ixos": {"config_method": "none", "telemetry": "none"}}},
)
"""The IxOS traffic-generator NOS, registered under ``fabricgym.nos``."""
