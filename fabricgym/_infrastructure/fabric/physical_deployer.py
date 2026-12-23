"""Physical platform deployer — pushes NOS-native config to physical devices via SSH."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import structlog

from fabricgym._domain.fabric.bound import BoundNode, BoundTopology
from fabricgym._domain.fabric.credentials import (
    CredentialStore,
    GnmiMtlsCredential,
    SSHCapableCredential,
)
from fabricgym._domain.fabric.deployed import (
    DeployedInterface,
    DeployedLink,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.desired import MergeOp, NodeDesiredState, StateDiff
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.platform import PlatformMapping
from fabricgym._domain.fabric.site import is_ip_literal
from fabricgym._infrastructure.fabric.addressing import (
    AddressPlan,
    address_plan_from_bound,
    declared_addressing_from_bound,
    effective_addressing_source,
)
from fabricgym._infrastructure.fabric.adopt import (
    AdoptDiff,
    allocate_conflicts,
    compute_adopt_diff,
    probe_all,
)
from fabricgym._infrastructure.fabric.attestation import AttestationResult, attest_full
from fabricgym._infrastructure.fabric.bundles import resolve_bundles
from fabricgym._infrastructure.fabric.deploy_halts import DeployValidationHalt
from fabricgym._infrastructure.fabric.desired_state import (
    build_desired_states,
)
from fabricgym._infrastructure.fabric.destroy_plan import DestroyStep
from fabricgym._infrastructure.fabric.drift_checker import DriftChecker, DriftError
from fabricgym._infrastructure.fabric.managed_ssh import ManagedSSHExecutor, require_ssh
from fabricgym._infrastructure.fabric.nos_adapter import (
    MergeCommandPlan,
    NodeSession,
    NOSAdapter,
    get_adapter,
)
from fabricgym._infrastructure.fabric.nos_registry import capabilities_for_kind
from fabricgym._infrastructure.fabric.physical_renderer import PhysicalRenderer
from fabricgym._infrastructure.fabric.protocols import PlatformDeployer, TeardownFailed
from fabricgym._infrastructure.fabric.readiness import await_node_ready
from fabricgym._infrastructure.fabric.state_diff import compute_state_diff, driver_overlays

logger = structlog.get_logger(__name__)


def log_law_changes(node: str, diff: StateDiff) -> None:
    """Log each change the spec forces on a pre-existing owned object: an
    overwrite (``modify``) or a removal (``delete``), with the journaled
    ``before`` that teardown restores."""
    for op in diff.ops:
        if op.kind == "modify":
            logger.info(
                "deploy_law_overwrite",
                node=node,
                table=op.table,
                key=op.key,
                before=op.before,
                after=op.after,
            )
        elif op.kind == "delete":
            logger.info(
                "deploy_law_remove", node=node, table=op.table, key=op.key, before=op.before
            )


# Kinds deploy never logs in to: a traffic-generator chassis owns its ports.
_NO_EXECUTOR_KINDS = frozenset({"ixos"})

_NOS_ADAPTERS_GUIDE = "https://keysight.github.io/fabricgym/contributing/nos-adapters.html"


def _unsupported_kind_nodes(bound: BoundTopology) -> list[str]:
    """``"<node> (<kind>)"`` for every node physical deploy cannot configure.

    Physical deploy configures a node only through the desired-state path
    (interfaces, addresses, MTU, VLANs); routing templates alone would leave
    it without interface config. A chassis kind gets no executor at all.
    """
    return [
        f"{n.name} ({n.kind})"
        for n in bound.nodes
        if not capabilities_for_kind(n.kind).desired_state and n.kind not in _NO_EXECUTOR_KINDS
    ]


class DeployDriftHalt(Exception):
    """Raised by deploy when source: adopt platform has drifted from the bound.

    The operator must either re-adopt or pass --force to override.
    """


class DeployAttestationHalt(RuntimeError):
    """Post-apply attestation/verification found the node NOT matching the
    intended target and deploy halted loudly (docs/site/contributing/design/desired-state-deploy.md#deploy-workflow): strict
    re-attestation still mismatched after the fallback reload, permissive
    owned config diverged (permissive never reloads -- fix the switch or the
    spec), or a Linux post-apply verify left desired state unrealized.

    Subclasses RuntimeError so pre-existing callers catching RuntimeError
    keep working; the CLI catches it alongside the other expected halts to
    print the message without a traceback.
    """


class DeployBundlesDown(DeployAttestationHalt):
    """LACP did not come up on every deployed bundle within the timeout
    (design doc link-bundling.md, "LACP check"). Permissive never reloads,
    so deploy fails loudly, naming each bundle and its unselected members."""


# How often deploy re-reads LACP state while waiting for the bundles.
_LACP_POLL_INTERVAL_S = 2.0


class DeployPartialFailure(Exception):
    """Raised when deploy() fails partway through applying changes to one or
    more nodes, after at least one node's write already landed.

    Wraps the original exception (via ``__cause__``) and carries a
    ``state=FAILED`` DeployedTopology containing exactly the
    applied_ops/config_baselines captured for nodes that were actually
    touched before the failure. The caller (the CLI) is responsible for
    persisting ``partial_topology`` to the deploy's output path -- without
    it, the record of what to restore (the `before` values for any forced
    overwrite already pushed) would be lost, since deploy() itself doesn't
    know the output path.
    """

    def __init__(self, cause: BaseException, *, partial_topology: DeployedTopology) -> None:
        super().__init__(str(cause))
        self.partial_topology = partial_topology


def _drift_lines(diff: AdoptDiff) -> list[str]:
    """One `  ~ ...` line per L3/BGP change in *diff*, for a drift halt message."""
    lines = [
        f"  ~ {node}:{iface}  bound={ch.before}  observed={ch.after}"
        for (node, iface), ch in diff.iface_changes.items()
    ]
    lines += [
        f"  ~ {node} bgp  bound={ch.before}  observed={ch.after}"
        for node, ch in diff.bgp_changes.items()
    ]
    return lines


@dataclass
class _DestroyRecords:
    """The physical platform_stash fields destroy reads."""

    credential_refs: dict[str, str]
    convergence_policies: dict[str, str]
    config_baselines: dict[str, Any]
    applied_ops: dict[str, list[dict[str, Any]]]
    desired_states: dict[str, Any]


@dataclass
class _NodeWork:
    """What executing one planned destroy step needs beyond the step itself."""

    node: DeployedNode
    # Set once the node passed the credential checks: destroy builds its
    # executor from this (and, for verify-hostname, dials with it).
    credential: SSHCapableCredential | None = None
    adapter: Any = None
    baseline: dict[str, Any] | None = None
    desired: NodeDesiredState | None = None
    # undo-ops: the teardown plan, handed to the driver's `apply_plan`; the
    # step shows its `plan_batches`.
    plan: MergeCommandPlan | None = None
    # skip: the warning destroy logs for it, if any...
    log_event: str | None = None
    # ...or the error that stopped planning its teardown, re-raised inside
    # destroy's per-node catch-all so it is logged where it always was.
    error: BaseException | None = None


@dataclass
class _DestroyRun:
    """State one destroy accumulates across its steps."""

    force: bool
    mismatches: list[str] = field(default_factory=list)
    hostnames_gated: bool = False
    roundtrip_failures: list[str] = field(default_factory=list)
    executors: dict[str, ManagedSSHExecutor] = field(default_factory=dict)
    # node -> the error that stopped its teardown
    failed_nodes: dict[str, str] = field(default_factory=dict)


def _ssh_credential(
    credentials: CredentialStore | None, cred_ref: str | None
) -> SSHCapableCredential | None:
    """The node's SSH-capable credential, or None when it has none."""
    if credentials is None or not cred_ref or cred_ref not in credentials:
        return None
    cred = credentials[cred_ref]
    return None if isinstance(cred, GnmiMtlsCredential) else cred


def open_node_session(
    *,
    name: str,
    kind: str,
    host: str,
    credential_ref: str | None,
    vrf: str | None,
    credential_store: CredentialStore,
) -> tuple[NOSAdapter, NodeSession]:
    """Resolve a node's SSH credential and open its session through its driver.

    The one place a node's login is resolved, shared by
    ``build_node_executors`` and ``fabricgym.fabric.node_driver``.

    Raises:
        ValueError: If the credential is missing from the store or is a gNMI
            mTLS credential.
    """
    if not credential_ref or credential_ref not in credential_store:
        raise ValueError(
            f"Node '{name}' has credential_ref='{credential_ref}' "
            f"which is not found in the credential store"
        )
    cred = credential_store[credential_ref]
    if isinstance(cred, GnmiMtlsCredential):
        raise ValueError(
            f"Node '{name}' has credential_ref='{credential_ref}' "
            f"which is a gNMI mTLS credential; SSH deployment requires "
            f"a password or SSH key credential"
        )
    return open_driver_session(kind=kind, host=host, credential=cred, vrf=vrf)


def open_driver_session(
    *, kind: str, host: str, credential: SSHCapableCredential, vrf: str | None
) -> tuple[NOSAdapter, NodeSession]:
    """Open a session to a node through its kind's driver, with a credential already in hand."""
    adapter = get_adapter(kind)
    return adapter, adapter.open_session(host=host, credential=credential, vrf=vrf)


def build_node_executors(
    bound: BoundTopology, credential_store: CredentialStore
) -> tuple[dict[str, ManagedSSHExecutor], dict[str, NOSAdapter]]:
    """Build per-node SSH executors + NOS adapters keyed by ``BoundNode.name``.

    The public route to this is ``fabricgym.fabric.node_executors``, a context
    manager that also guarantees executor teardown. Called directly only by
    other infrastructure code (e.g. ``PhysicalPlatformDeployer.deploy``) that
    already owns its own teardown.
    """
    executors: dict[str, ManagedSSHExecutor] = {}
    adapters: dict[str, NOSAdapter] = {}
    for node in bound.nodes:
        if node.kind == "ixos":
            # Phase 1: the traffic generator's own controller owns port
            # lifecycle for AresONE chassis. fabricgym
            # never SSHes to it at deploy time. Skip executor + adapter for
            # this node; _build_deployed_nodes synthesizes the DeployedNode
            # from inventory host + the address plan.
            continue
        if not node.host:
            raise ValueError(
                f"Node '{node.name}' has no host; physical deploys require "
                "an inventory-populated BoundNode.host"
            )
        adapter, session = open_node_session(
            name=node.name,
            kind=node.kind,
            host=node.control_address or node.host,
            credential_ref=node.credential_ref,
            vrf=node.vrf,
            credential_store=credential_store,
        )
        executors[node.name] = require_ssh(session)
        adapters[node.name] = adapter
    return executors, adapters


def check_prior_hostnames(
    bound: BoundTopology,
    *,
    observed: dict[str, str],
    prior: dict[str, str],
    force: bool = False,
) -> None:
    """Compare live hostnames of IP-only-bound nodes against the previous
    deploy's record. Name-bound nodes are excluded — the live hostname
    validation already covers them. Raises DriftError unless *force*."""
    mismatches = [
        (node.name, prior[node.name], observed[node.name])
        for node in bound.nodes
        if node.host
        and is_ip_literal(node.host)
        and node.name in prior
        and node.name in observed
        and prior[node.name] != observed[node.name]
    ]
    if not mismatches:
        return
    lines = "\n".join(
        f"  {name}: reported '{was}' at the last deploy but reports '{now}' now"
        for name, was, now in mismatches
    )
    if force:
        logger.warning("deploy_prior_hostname_mismatch_forced", mismatches=len(mismatches))
        return
    raise DriftError(
        f"Recorded-hostname mismatch on {len(mismatches)} node(s):\n{lines}\n\n"
        "The box at that address appears to have changed identity since the "
        "previous deploy. Fix the lab (or the site file), or pass --force to "
        "accept the new identity."
    )


class PhysicalPlatformDeployer(PlatformDeployer):
    """Deploy configuration to physical devices via SSH.

    Conforms to the PlatformDeployer protocol (deploy, destroy).
    """

    def __init__(
        self,
        mapping: PlatformMapping,
        credential_store: CredentialStore,
        config_dirs: list[Path] | None = None,
        *,
        lacp_timeout_s: float = 60.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._mapping = mapping
        self._credential_store = credential_store
        self._renderer = PhysicalRenderer(mapping, config_dirs)
        self._lacp_timeout_s = lacp_timeout_s
        self._sleep = sleep
        self._clock = clock

    # ------------------------------------------------------------------
    # deploy
    # ------------------------------------------------------------------

    def deploy(
        self,
        bound: BoundTopology,
        force: bool = False,
        prior_hostnames: dict[str, str] | None = None,
        prior_baselines: dict[str, Any] | None = None,
        rebless_baseline: bool = False,
    ) -> DeployedTopology:
        """Push NOS config to each node and return a DeployedTopology.

        *prior_baselines* carries the previous deploy's frozen render anchors
        (``deploy_baselines``): a SONiC node's target is rendered from its
        prior baseline when one exists, so out-of-band drift can't silently
        launder itself into the intended config. *rebless_baseline* discards
        the prior anchors and re-captures (deliberate out-of-band change).
        """
        if bound.platform != self._mapping.name:
            raise ValueError(
                f"platform mismatch: BoundTopology targets '{bound.platform}' "
                f"but deployer is '{self._mapping.name}'"
            )

        verbatim_nodes = [n.name for n in bound.nodes if n.config_mode == "verbatim"]
        if verbatim_nodes:
            raise ValueError(
                "verbatim configs are not yet supported on physical deploys "
                "(a known limitation); re-author the node as managed or deploy to "
                f"containerlab (nodes: {sorted(verbatim_nodes)!r})"
            )

        unsupported = _unsupported_kind_nodes(bound)
        if unsupported:
            raise DeployValidationHalt(
                "physical deploy configures a node through its NOS adapter's "
                "desired-state methods, which these kinds lack: "
                f"{', '.join(unsupported)}. A physical NOS must implement them; see "
                f"{_NOS_ADAPTERS_GUIDE}"
            )

        from fabricgym._infrastructure.fabric.bound_validation import (
            validate_bound_l3,
            validate_bundles,
            validate_counter_poll,
            validate_qos_vocabulary,
            validate_strict_convergence,
        )

        # The site's `mode:`, recorded at build, wins over the platform's `source`.
        addressing_source = effective_addressing_source(bound, self._mapping.addressing)

        validate_bound_l3(
            bound, addressing_source=addressing_source
        )  # raises BoundL3Incomplete on null L3 (skipped when source: none)
        validate_bundles(bound, deployer="physical")
        validate_strict_convergence(bound)
        validate_qos_vocabulary(bound)
        validate_counter_poll(bound)

        if addressing_source == "none":
            routing_nodes = {n.name: n.routing for n in bound.nodes if n.routing}
            if routing_nodes:
                lines = [
                    f"  {name}: {', '.join(templates)} (profile '{node.profile}')"
                    for name, templates in routing_nodes.items()
                    for node in bound.nodes
                    if node.name == name
                ]
                raise DeployValidationHalt(
                    "Routing templates cannot deploy on an addressing source: none "
                    "platform — fabricgym manages no L3 there, so there are no "
                    "fabric IPs to render a router-id or neighbors from:\n"
                    + "\n".join(lines)
                    + "\n\nRemove the `routing:` declaration from the spec/profile "
                    "(or move the lab to an L3-managed platform) and re-bind."
                )

        # A link-less host deploys (a hosts-only fabric); anything else with no
        # fabric interfaces can't be described or checked, so refuse before writing.
        linkless = [
            n.name
            for n in bound.nodes
            if not n.interfaces and n.role != NodeRole.HOST and n.kind != "ixos"
        ]
        if linkless:
            raise DeployValidationHalt(
                "Only hosts may be link-less on a physical fabric (a hosts-only fabric); "
                f"{', '.join(sorted(linkless))} are not hosts and have no links. "
                "Add their links, or remove them from the fabric."
            )

        # Build per-node executors + adapters FIRST. On physical, bound.host
        # is guaranteed non-None by the matcher, so no address plan is
        # needed to resolve the SSH target.
        executors, adapters = build_node_executors(bound, self._credential_store)

        # Drift check: hostnames + LLDP neighbors must match bound before push.
        observed_hostnames = DriftChecker().verify(bound, executors, adapters)
        check_prior_hostnames(
            bound, observed=observed_hostnames, prior=prior_hostnames or {}, force=force
        )

        # `addressing.source: none` means no L3 is authored/desired on this
        # platform (the lab's L3 is pre-configured by hand) -- the adopt
        # probe/diff/DeployDriftHalt machinery below is entirely about L3,
        # so it doesn't apply here. Go straight to an empty AddressPlan and
        # let the desired-state merge loop below push L2/QoS state instead.
        adopt_diff: AdoptDiff | None = None
        if addressing_source == "none":
            plan: AddressPlan = AddressPlan()
        else:
            # Discover live L3 + BGP via the same primitive that topology adopt uses.
            discovered = probe_all(bound, executors=executors, adapters=adapters)

            # Diff against bound. Whether this alone is grounds to short-circuit
            # is decided below, once the desired-state merge diff (pass 1)
            # is known too -- an empty L3 diff must not mask L2/QoS drift.
            adopt_diff = compute_adopt_diff(existing=bound, discovered=discovered)
            is_adopt_platform = addressing_source == "adopt"

            if not adopt_diff.is_empty():
                if is_adopt_platform and not force:
                    msg_lines = [
                        "Drift detected on a source: adopt platform. The lab no longer matches the bound topology's adopted plan.",
                        "",
                        *_drift_lines(adopt_diff),
                    ]
                    msg_lines += [
                        "",
                        "Option 1: re-adopt — `fabricgym fabric adopt --topology <bound> --apply` then re-run deploy.",
                        "Option 2: force-apply the bound's plan over the divergent lab state — `fabricgym fabric deploy ... --force`. This will push commands and may blip the data plane.",
                    ]
                    raise DeployDriftHalt("\n".join(msg_lines))

                conflicts = allocate_conflicts(adopt_diff)
                if addressing_source == "allocate" and not conflicts.is_empty() and not force:
                    asn_differs = any(
                        ch.before is not None
                        and ch.after is not None
                        and ch.before[0] != ch.after[0]
                        for ch in conflicts.bgp_changes.values()
                    )
                    raise DeployDriftHalt(
                        "\n".join(
                            [
                                "Live L3 differs from the bound on a source: allocate deploy. "
                                "Pushing the bound's plan would configure its addresses over the device's own.",
                                "",
                                *_drift_lines(conflicts),
                                "",
                                "Option 1: clear the device's L3 (for a VM stand-in, recreate the VM) and re-run deploy.",
                                "Option 2: push the bound's plan anyway — `fabricgym fabric deploy ... --force`.",
                                *(
                                    [
                                        "`--force` cannot replace a running BGP ASN — FRR rejects "
                                        "`router bgp <asn>` while another ASN runs — so clear BGP on the device first."
                                    ]
                                    if asn_differs
                                    else []
                                ),
                            ]
                        )
                    )

                logger.warning(
                    "deploy_apply_with_diff",
                    iface_changes=len(adopt_diff.iface_changes),
                    bgp_changes=len(adopt_diff.bgp_changes),
                    forced=force,
                    addressing_source=addressing_source,
                )

            # The bound is authoritative on `allocate` and `adopt`: build stamped
            # the plan (the allocator runs only at build), so deploy derives it
            # from the bound's L3 fields. Computed unconditionally (not just on a
            # non-empty L3 diff) since the pass-1 merge diff below needs a real
            # plan to build desired state from. BoundNode.host is the SSH target,
            # not an input; _build_deployed_nodes reads node.host directly.
            plan = address_plan_from_bound(bound)

        before_snapshots, credential_refs = self._capture_before_snapshots(
            bound,
            executors,
            adapters,
        )

        # ------------------------------------------------------------------
        # Desired-state deploy: ONE workflow for every node (see
        # docs/site/contributing/design/desired-state-deploy.md#deploy-workflow).
        # Pass 1 (plan) runs unconditionally, for every addressing source --
        # an empty L3 diff on an adopt/allocate platform must not skip L2/QoS
        # discovery, or drift there would go silently unnoticed.
        # ------------------------------------------------------------------
        desired_states = build_desired_states(bound, plan)
        convergence_policies = {
            n.name: n.convergence for n in bound.nodes if n.name in desired_states
        }
        ds_nodes = [n for n in bound.nodes if n.name in desired_states]

        config_baselines: dict[str, Any] = {}  # fresh capture -- teardown anchor
        deploy_baselines: dict[str, Any] = {}  # frozen render anchor (SONiC)
        rendered_targets: dict[str, Any] = {}  # baseline (+) law (SONiC)
        node_diffs: dict[str, StateDiff] = {}
        node_overlays: dict[str, dict[str, dict[str, dict[str, Any]]]] = {}
        pass1_attest: dict[str, AttestationResult] = {}

        for node in ds_nodes:
            executor = executors[node.name]
            adapter = adapters[node.name]
            desired = desired_states[node.name]

            capture = adapter.fetch_config_snapshot(executor)
            config_baselines[node.name] = capture
            live = adapter.discover_desired_scope(executor, desired)
            # Bundle names follow the live bundles holding our ports (design
            # doc link-bundling.md, "Resolving the name"). The resolved state
            # replaces the built one for the rest of the deploy -- diff,
            # renders, attestation, post-apply verify -- and is what the
            # stash records, so teardown and drift read the resolved name.
            desired = resolve_bundles(desired, live)
            desired_states[node.name] = desired
            overlays = driver_overlays(adapter, desired)
            node_overlays[node.name] = overlays
            # The spec is unconditional law over the owned scope: an owned
            # object whose live value differs from desired is overwritten
            # (force=True always), never a halt. The prior value is journaled
            # below so teardown can restore it.
            node_diffs[node.name] = compute_state_diff(desired, live, force=True, overlays=overlays)
            log_law_changes(node.name, node_diffs[node.name])

            if not capabilities_for_kind(node.kind).strict:
                continue
            # Baseline resolution (docs/site/contributing/design/desired-state-deploy.md#baseline-resolution): the prior frozen anchor
            # always wins (unless deliberately reblessed), then a supplied
            # `initial_config` file on a FIRST deploy, then a fresh capture.
            prior = (prior_baselines or {}).get(node.name)
            if prior is not None and not rebless_baseline:
                deploy_baselines[node.name] = prior
            # `--rebless-baseline` with no prior anchor has nothing to rebless
            # (it exists to replace an OLD anchor), so the supplied file still
            # seeds the first deploy.
            elif node.initial_config and prior is None:
                supplied = json.loads(Path(node.initial_config).read_text())
                if node.convergence == "permissive":
                    # Warn/confirm happened in the CLI. Record file (+) law as
                    # the baseline; NEVER reload (design decision D5) -- the
                    # node is otherwise an ordinary permissive node.
                    deploy_baselines[node.name] = adapter.render_replace_config(supplied, desired)
                else:
                    # Strict: the file IS the whole-file contract. No special
                    # apply path -- pass-1 attest_full(capture, target) fails
                    # against the live switch and the loop's fallback reload
                    # converges, exactly like any other strict deploy.
                    deploy_baselines[node.name] = supplied
            else:
                deploy_baselines[node.name] = capture
            target = adapter.render_replace_config(deploy_baselines[node.name], desired)
            rendered_targets[node.name] = target
            if node.convergence == "strict":
                # Pass-1 attestation: detects out-of-scope drift the owned
                # diff cannot see, so it must defeat the global short-circuit.
                pass1_attest[node.name] = attest_full(capture, target)

        # Widened no-op short-circuit: only when the L3 diff (if any -- absent
        # for source: none) AND every owned-scope diff are empty AND every
        # strict node's pass-1 attestation is clean. An empty L3 diff with a
        # non-empty diff (or strict out-of-scope drift) elsewhere falls
        # through to the apply loop below instead of returning early (the
        # DeployDriftHalt gate above is unaffected -- it fires purely off the
        # L3 diff, before this point).
        merge_diffs_empty = all(d.is_empty() for d in node_diffs.values())
        strict_attest_ok = all(a.ok() for a in pass1_attest.values())
        if (
            adopt_diff is not None
            and adopt_diff.is_empty()
            and merge_diffs_empty
            and strict_attest_ok
        ):
            logger.info(
                "deploy_short_circuit_no_changes",
                node_count=len(bound.nodes),
                link_count=len(bound.links),
            )
            # Nothing was pushed, but bundles already in place must still be
            # up: the check only reads.
            self._await_bundles(ds_nodes, desired_states, executors, adapters)
            # Re-stamp the pass-1 stash even though nothing was pushed: the
            # CLI unconditionally overwrites the deployed YAML, so returning
            # without extra_stash would erase `deploy_baselines` and the next
            # deploy would re-capture -- thawing the freeze (see the stash
            # comment below the apply-loop accumulators). `config_baselines`
            # and `applied_ops` stay empty: no node was touched, and destroy
            # keys its per-node work off them, so every node still tears
            # down as a no-op. `attestations` carries only the strict nodes'
            # passing pass-1 full attestations -- permissive nodes have no
            # attestation here because no apply loop ran.
            return self._build_deployed_topology(
                bound,
                plan=None,
                executors=executors,
                before_snapshots=before_snapshots,
                after_snapshots=before_snapshots,
                credential_refs=credential_refs,
                observed_hostnames=observed_hostnames,
                extra_stash={
                    "convergence_policies": convergence_policies,
                    "config_baselines": {},
                    "deploy_baselines": deploy_baselines,
                    "rendered_targets": rendered_targets,
                    "attestations": {name: att.model_dump() for name, att in pass1_attest.items()},
                    "applied_ops": {},
                    "desired_states": {
                        name: ds.model_dump() for name, ds in desired_states.items()
                    },
                },
            )

        # `applied_ops`/`stashed_baselines` accumulate only entries for nodes
        # that actually had something pushed -- an untouched node (empty
        # diff, genuinely idempotent) must NOT appear in the final stash, or
        # the CLI's stale-deploy guard (`_refuse_stale_deploy`) would refuse
        # every subsequent idempotent re-deploy of this bound.
        # `convergence_policies` is deliberately NOT filtered the same way:
        # it's built once, above, for every node regardless of whether it's
        # touched, so `_platform_destroy` can tell "never part of this
        # feature" (absent -- loud skip) apart from "touched or genuinely
        # no-op" (present, applied_ops absent -- silent skip).
        # `deploy_baselines`/`rendered_targets` are likewise unfiltered (every
        # SONiC desired-state node): the frozen render anchor must survive
        # even a no-op re-deploy, or the freeze would thaw.
        # `config_baselines` (unfiltered, pass-1) stays local -- the stash
        # gets the touched-only `stashed_baselines` view.
        # All three accumulators are declared BEFORE `_finalize` so the
        # partial-failure path can stash whatever completed.
        applied_ops: dict[str, list[dict[str, Any]]] = {}
        stashed_baselines: dict[str, Any] = {}
        attestations: dict[str, dict[str, Any]] = {}

        def _finalize(state: DeploymentState, after: dict[str, Any]) -> DeployedTopology:
            return self._build_deployed_topology(
                bound,
                plan=plan,
                executors=executors,
                before_snapshots=before_snapshots,
                after_snapshots=after,
                credential_refs=credential_refs,
                state=state,
                observed_hostnames=observed_hostnames,
                extra_stash={
                    "convergence_policies": convergence_policies,
                    "config_baselines": stashed_baselines,
                    "deploy_baselines": deploy_baselines,
                    "rendered_targets": rendered_targets,
                    "attestations": attestations,
                    "applied_ops": applied_ops,
                    "desired_states": {
                        name: ds.model_dump() for name, ds in desired_states.items()
                    },
                },
            )

        try:
            for node in ds_nodes:
                executor = executors[node.name]
                adapter = adapters[node.name]
                desired = desired_states[node.name]
                diff = node_diffs[node.name]
                pushed = False

                if not diff.is_empty():
                    mcp = adapter.plan_merge_commands(diff, desired)
                    try:
                        adapter.apply_plan(executor, mcp)
                    except Exception:
                        # The executor cannot say how far the batch got, and
                        # whatever ran before the failure (removals, created
                        # bundles and VLANs, overwritten fields) must be undone.
                        # Journal every op of the plan: each undo is guarded
                        # or idempotent, so teardown skips what never ran.
                        applied_ops[node.name] = [op.model_dump() for op in diff.ops]
                        stashed_baselines[node.name] = config_baselines[node.name]
                        raise
                    applied_ops[node.name] = [op.model_dump() for op in diff.ops]
                    stashed_baselines[node.name] = config_baselines[node.name]
                    pushed = True
                else:
                    logger.info("deploy_short_circuit_no_changes", node=node.name)

                if capabilities_for_kind(node.kind).strict:
                    target = rendered_targets[node.name]
                    post = (
                        adapter.fetch_config_snapshot(executor)
                        if pushed
                        else config_baselines[node.name]
                    )
                    if node.convergence == "strict":
                        att = attest_full(post, target)
                        if not att.ok():
                            # A successful fallback stashes only the (clean)
                            # post-reload re-attestation, so the diff that
                            # triggered the reload has to be logged here or the
                            # cause is lost.
                            for line in att.diff_lines:
                                logger.warning("strict_attestation_diff", node=node.name, diff=line)
                            logger.warning(
                                "strict_attestation_failed_falling_back",
                                node=node.name,
                                diffs=len(att.diff_lines),
                            )
                            adapter.apply_replace(executor, target)
                            stashed_baselines[node.name] = config_baselines[node.name]
                            elapsed = await_node_ready(executor, adapter, desired)
                            logger.info(
                                "strict_fallback_reload_recovered",
                                node=node.name,
                                elapsed_s=round(elapsed, 1),
                            )
                            post = adapter.fetch_config_snapshot(executor)
                            att = attest_full(post, target)
                            if not att.ok():
                                raise DeployAttestationHalt(
                                    f"strict attestation failed on '{node.name}' even "
                                    "after config reload of the intended target:\n"
                                    + "\n".join(att.diff_lines)
                                )
                    else:
                        att = adapter.attest_owned(post, target, desired)
                        for line in att.info_lines:
                            logger.info("attest_unowned_drift", node=node.name, diff=line)
                        if not att.ok():
                            raise DeployAttestationHalt(
                                f"permissive attestation failed on '{node.name}': owned "
                                "config does not match the intended target (permissive "
                                "never reloads -- fix the switch or the spec):\n"
                                + "\n".join(att.diff_lines)
                            )
                    attestations[node.name] = att.model_dump()
                else:
                    # Linux (both policies): discovered-state verify, as
                    # before. force=True -- there are no conflicts anymore;
                    # a residual mismatch shows up as ops.
                    if pushed:
                        live2 = adapter.discover_desired_scope(executor, desired)
                        verify_diff = compute_state_diff(
                            desired,
                            live2,
                            force=True,
                            overlays=node_overlays[node.name],
                        )
                        if not verify_diff.is_empty():
                            remaining = [
                                f"  ~ {op.table} {op.key} -> {op.after}" for op in verify_diff.ops
                            ]
                            raise DeployAttestationHalt(
                                f"post-apply verify failed on '{node.name}': desired "
                                "state was not fully realized:\n" + "\n".join(remaining)
                            )
                    attestations[node.name] = AttestationResult(
                        scope="owned", diff_lines=[]
                    ).model_dump()

            self._await_bundles(ds_nodes, desired_states, executors, adapters)

            # Routing (BGP/etc.) command templates are still pushed via the
            # renderer -- but only the routing portion; interface/global
            # config for desired-state kinds now flows through the unified
            # loop above. Pushed after that loop's readiness gate (FRR is
            # not config_db -- `config reload` doesn't touch it -- but the
            # box must be reachable again before we SSH to push it).
            routing_cmd_plans = self._renderer.render_routing_only(bound, plan)
            for cmd_plan in routing_cmd_plans:
                # Skip ixos nodes (no executor created — the traffic
                # generator's own controller owns the chassis).
                if cmd_plan.node_name not in executors:
                    continue
                executor = executors[cmd_plan.node_name]
                if cmd_plan.commands:
                    executor.execute_batch(cmd_plan.commands)
                if cmd_plan.save_command:
                    executor.execute_batch([cmd_plan.save_command])

            # Default routes for physical linux-host nodes aren't modeled by
            # NodeDesiredState yet (see render_host_routes_only) -- pushed
            # here, alongside routing, rather than as part of the
            # merge/replace loops above.
            host_route_cmd_plans = self._renderer.render_host_routes_only(bound, plan)
            for cmd_plan in host_route_cmd_plans:
                if cmd_plan.node_name not in executors:
                    continue
                executor = executors[cmd_plan.node_name]
                if cmd_plan.commands:
                    executor.execute_batch(cmd_plan.commands)

            after_snapshots, _after_credential_refs = self._capture_before_snapshots(
                bound,
                executors,
                adapters,
            )
        except Exception as exc:
            if not (applied_ops or stashed_baselines):
                # Nothing landed on any node yet -- there is no partial state
                # to lose, so there is nothing for a partial-stash to add.
                raise
            # At least one node's write already landed. Losing its
            # applied_ops/config_baselines here -- especially the recorded
            # `before` values for a forced overwrite -- would mean there is
            # no record left of what to restore on a shared device. Persist
            # a FAILED-state partial topology on the exception so the CLI
            # can write it to disk before exiting.
            partial = _finalize(DeploymentState.FAILED, after=before_snapshots)
            raise DeployPartialFailure(exc, partial_topology=partial) from exc

        return _finalize(DeploymentState.DEPLOYED, after=after_snapshots)

    def _await_bundles(
        self,
        nodes: list[BoundNode],
        desired_states: dict[str, NodeDesiredState],
        executors: dict[str, ManagedSSHExecutor],
        adapters: dict[str, NOSAdapter],
    ) -> None:
        """Wait for LACP on every bundle of every node, or fail loudly.

        Runs once every node is applied: one end cannot negotiate until its
        peer is pushed. Reused bundles are checked too (it only reads)."""
        bundles = {
            node.name: {b.name: list(b.members) for b in desired_states[node.name].bundles}
            for node in nodes
            if desired_states[node.name].bundles
        }
        if not bundles:
            return
        deadline = self._clock() + self._lacp_timeout_s
        while True:
            problems = {
                name: found
                for name, node_bundles in bundles.items()
                if (found := adapters[name].bundle_problems(executors[name], node_bundles))
            }
            if not problems:
                logger.info("deploy_bundles_up", nodes=sorted(bundles))
                return
            if self._clock() >= deadline:
                lines = [f"  {name}: {p}" for name, found in problems.items() for p in found]
                raise DeployBundlesDown(
                    f"LACP did not come up within {self._lacp_timeout_s:g}s on "
                    f"{len(lines)} bundle(s):\n" + "\n".join(lines) + "\n\nCheck the "
                    "peer's bundle and the member links' cabling and LACP settings; "
                    "deploy never reloads to recover."
                )
            self._sleep(_LACP_POLL_INTERVAL_S)

    # ------------------------------------------------------------------
    # destroy
    # ------------------------------------------------------------------

    def plan_destroy(
        self,
        deployed: DeployedTopology,
        credentials: CredentialStore | None,
        *,
        force: bool = False,
    ) -> list[DestroyStep]:
        """The steps `destroy` runs, from the deployed file's records alone.

        First one `verify-hostname` per node whose recorded hostname destroy
        checks; then, per node in order, either a `skip` naming why (the
        reason destroy logs, or the error that stops its teardown), or
        `undo-ops` (when ops were applied) followed by `attest-or-reload`
        (strict SONiC) or `roundtrip-check` (everything else with a desired
        state). Pure: no SSH; the adapters only build command strings.
        """
        return [step for step, _ in self._planned_destroy(deployed, credentials, force=force)]

    def _planned_destroy(
        self,
        deployed: DeployedTopology,
        credentials: CredentialStore | None,
        *,
        force: bool,
    ) -> list[tuple[DestroyStep, _NodeWork]]:
        """Each planned step paired with what executing it needs."""
        stash = deployed.platform_stash.get("physical", {})
        credential_refs = stash.get("credential_refs", {})
        _MODE_MIGRATION = {"merge": "permissive", "replace": "strict"}
        convergence_policies = stash.get("convergence_policies") or {
            name: _MODE_MIGRATION.get(mode, mode)
            for name, mode in stash.get("deploy_modes", {}).items()
        }
        records = _DestroyRecords(
            credential_refs=credential_refs,
            convergence_policies=convergence_policies,
            config_baselines=stash.get("config_baselines", {}),
            applied_ops=stash.get("applied_ops", {}),
            desired_states=stash.get("desired_states", {}),
        )

        planned: list[tuple[DestroyStep, _NodeWork]] = []
        # Pre-pass: every hostname is checked before anything is restored.
        for node in deployed.nodes:
            if not node.hostname or getattr(node.executor, "type", None) != "ssh":
                continue
            cred = _ssh_credential(credentials, credential_refs.get(node.name))
            if cred is None:
                continue
            outcome = (
                "a mismatch would be overridden (--force) with a warning"
                if force
                else "on a mismatch cleanup refuses before restoring anything on any node, "
                "unless --force"
            )
            planned.append(
                (
                    DestroyStep(
                        node=node.name,
                        action="verify-hostname",
                        summary=(
                            f"Reads the hostname of {node.name} ({node.control_address}) and "
                            f"compares it with the recorded '{node.hostname}': {outcome}. "
                            "If the node cannot be reached the check is skipped with a warning."
                        ),
                    ),
                    _NodeWork(node=node, credential=cred),
                )
            )
        for node in deployed.nodes:
            planned.extend(self._plan_node(node, credentials, records))
        return planned

    def _plan_node(
        self,
        node: DeployedNode,
        credentials: CredentialStore | None,
        records: _DestroyRecords,
    ) -> list[tuple[DestroyStep, _NodeWork]]:
        """One node's steps, decided in the order destroy has always decided them."""

        def skip(reason: str, work: _NodeWork) -> list[tuple[DestroyStep, _NodeWork]]:
            return [
                (DestroyStep(node=node.name, action="skip", summary=f"Skipped: {reason}"), work)
            ]

        cred_ref = records.credential_refs.get(node.name)
        if credentials is None or not cred_ref or cred_ref not in credentials:
            missing = (
                "no credential store was given"
                if credentials is None
                else f"credential_ref '{cred_ref}' is not in the credential store"
                if cred_ref
                else "no credential_ref is recorded for it"
            )
            return skip(
                f"no credentials ({missing}), so nothing on it is restored.",
                _NodeWork(node=node, log_event="destroy_skip_no_cred"),
            )
        cred = credentials[cred_ref]
        if isinstance(cred, GnmiMtlsCredential):
            return skip(
                f"its credential '{cred_ref}' is a gNMI mTLS credential, which cannot "
                "open SSH, so nothing on it is restored.",
                _NodeWork(node=node, log_event="destroy_skip_gnmi_mtls_cred"),
            )
        # Past the credential checks: destroy builds this node's executor
        # whatever follows (it opens no connection until a command is sent).
        work = _NodeWork(node=node, credential=cred)
        try:
            adapter = get_adapter(node.kind)
            baseline = records.config_baselines.get(node.name)
            desired_raw = records.desired_states.get(node.name)
            desired = NodeDesiredState.model_validate(desired_raw) if desired_raw else None
            work.adapter, work.baseline, work.desired = adapter, baseline, desired
            policy = records.convergence_policies.get(node.name)
            node_ops = records.applied_ops.get(node.name)

            if policy == "strict" and capabilities_for_kind(node.kind).strict:
                if baseline is None:
                    # `convergence_policies` is populated for every node
                    # regardless of whether it was touched (see deploy()),
                    # but `config_baselines` only for ones that actually
                    # had a push -- a genuinely-idempotent strict node (or
                    # one a partial deploy failure never reached)
                    # legitimately has no baseline. Silent, mirroring the
                    # merge branch's no-op skip below.
                    return skip(
                        "strict, but no baseline was captured (the deploy pushed nothing "
                        "to it), so there is nothing to undo.",
                        work,
                    )
                # Undo exactly what was applied, then prove the round trip
                # landed (attest-or-reload).
                steps: list[tuple[DestroyStep, _NodeWork]] = []
                if node_ops:
                    steps.append(self._plan_undo(node, adapter, node_ops, baseline, work, policy))
                steps.append(
                    (
                        DestroyStep(
                            node=node.name,
                            action="attest-or-reload",
                            summary=(
                                f"Attests the whole config of {node.name} against the captured "
                                "baseline, and restores the captured baseline with a config "
                                "replace and reload if attestation fails."
                            ),
                        ),
                        work,
                    )
                )
                return steps

            if node.name not in records.convergence_policies:
                # No entry at all -- this deploy predates the desired-state
                # feature (or the node was never part of one), not a
                # legitimately-empty diff. Skip loudly rather than
                # silently dropping the pre-existing restore behavior.
                return skip(
                    "no convergence policy is recorded for it (the deploy predates "
                    "desired-state deploys), so nothing on it is restored.",
                    _NodeWork(node=node, credential=cred, log_event="destroy_skip_unknown_mode"),
                )
            if not node_ops:
                return skip(
                    "no applied operations are recorded, so there is nothing to undo.", work
                )
            if baseline is None:
                return skip("no baseline was captured, so there is nothing to restore.", work)

            steps = [self._plan_undo(node, adapter, node_ops, baseline, work, policy)]
            if desired is not None:
                steps.append(
                    (
                        DestroyStep(
                            node=node.name,
                            action="roundtrip-check",
                            summary=(
                                f"Checks that the config fabricgym owns on {node.name} is back "
                                "to its captured baseline; a mismatch fails cleanup once every "
                                "node has been torn down. Never reloads."
                            ),
                        ),
                        work,
                    )
                )
            return steps
        except Exception as exc:  # noqa: BLE001 — destroy's per-node catch-all re-raises it
            return skip(
                f"its teardown cannot be planned: {exc}",
                _NodeWork(node=node, credential=cred, error=exc),
            )

    @staticmethod
    def _plan_undo(
        node: DeployedNode,
        adapter: Any,
        node_ops: list[dict[str, Any]],
        baseline: dict[str, Any],
        work: _NodeWork,
        policy: str | None,
    ) -> tuple[DestroyStep, _NodeWork]:
        mcp = adapter.generate_teardown_commands([MergeOp(**op) for op in node_ops], baseline)
        work.plan = mcp
        batches = adapter.plan_batches(mcp)
        return (
            DestroyStep(
                node=node.name,
                action="undo-ops",
                summary=(
                    f"Undoes the {len(node_ops)} operation(s) the deploy applied to {node.name} "
                    f"({policy}), putting back the values recorded before the deploy."
                ),
                commands=tuple(cmd for batch in batches for cmd in batch),
            ),
            work,
        )

    def _platform_destroy(self, deployed: DeployedTopology, *, force: bool = False) -> None:
        """Restore pre-deploy configuration, convergence-policy-aware (docs/site/contributing/design/desired-state-deploy.md#teardown).

        Runs exactly the steps `plan_destroy` returns. Both policies undo
        exactly the ops that were applied; they differ only in the
        verification scope afterwards (strict: whole-file attestation
        against the baseline, healed by a baseline reload on mismatch;
        permissive: ownership-scoped round trip, never reloads).

        Every recorded hostname is checked first; a mismatch refuses the
        whole destroy (unless *force*) before any node step runs.

        Best-effort per node -- one node's failure must not abort teardown
        of the rest, so destroy is attempted on every node before anything
        is raised. A node whose restore step fails (its undo batch raises,
        or its teardown could not be planned) and every round-trip
        verification failure (both policies, including a strict node's
        heal-reload erroring) accumulate across the loop and are raised
        once, together, as `TeardownFailed` -- never mid-loop. `destroy()`
        then never marks the record destroyed, so cleanup can be rerun:
        every undo is guarded or idempotent, so a rerun skips what is
        already restored.
        """
        run = _DestroyRun(force=force)
        for step, work in self._planned_destroy(deployed, self._credential_store, force=force):
            if step.action != "verify-hostname":
                self._gate_recorded_hostnames(run)
            self._execute_step(step, work, run)
        self._gate_recorded_hostnames(run)

        sections = []
        if run.failed_nodes:
            sections.append(
                f"teardown failed on {len(run.failed_nodes)} node(s); the rest of each "
                "failed node's teardown (including its config save) did not run:\n"
                + "\n".join(f"  {name}: {err}" for name, err in run.failed_nodes.items())
            )
        if run.roundtrip_failures:
            sections.append(
                "teardown round-trip verification failed -- owned "
                "config did not restore to its pre-deploy value:\n"
                + "\n".join(run.roundtrip_failures)
            )
        if sections:
            raise TeardownFailed("\n".join(sections))

    @staticmethod
    def _gate_recorded_hostnames(run: _DestroyRun) -> None:
        """After the last verify-hostname step: refuse on a mismatch unless forced. Once."""
        if run.hostnames_gated:
            return
        run.hostnames_gated = True
        if run.mismatches and not run.force:
            raise DriftError(
                f"Recorded-hostname mismatch on {len(run.mismatches)} node(s):\n"
                + "\n".join(run.mismatches)
                + "\n\nRefusing to restore config onto a switch that no longer "
                "matches this deploy record. Pass --force to override."
            )
        if run.mismatches:
            logger.warning("destroy_hostname_mismatch_forced", nodes=len(run.mismatches))

    def _execute_step(self, step: DestroyStep, work: _NodeWork, run: _DestroyRun) -> None:
        """Run one planned step against the node."""
        node = work.node
        if step.action == "verify-hostname":
            self._verify_recorded_hostname(work, run)
            return
        if node.name in run.failed_nodes:
            return  # an earlier step of this node failed; the rest of it is not attempted
        try:
            if work.credential is not None and node.name not in run.executors:
                run.executors[node.name] = require_ssh(
                    (work.adapter or get_adapter(node.kind)).open_session(
                        host=node.control_address,
                        credential=work.credential,
                        vrf=getattr(node.executor, "vrf", None),
                    )
                )
            if step.action == "skip":
                if work.error is not None:
                    raise work.error
                if work.log_event is not None:
                    logger.warning(work.log_event, node=node.name)
                return
            executor = run.executors[node.name]
            if step.action == "undo-ops":
                assert work.plan is not None
                work.adapter.apply_plan(executor, work.plan)
            elif step.action == "attest-or-reload":
                self._attest_or_reload(executor, work, run)
            elif step.action == "roundtrip-check":
                self._roundtrip_check(executor, work, run)
        except Exception as exc:  # noqa: BLE001 -- raised for every node after the loop
            run.failed_nodes[node.name] = str(exc).strip() or type(exc).__name__
            logger.warning("destroy_node_failed", node=node.name, exc_info=True)

    @staticmethod
    def _verify_recorded_hostname(work: _NodeWork, run: _DestroyRun) -> None:
        """Dial the node and compare its hostname with the recorded one.
        SSH failures warn and skip (destroy stays best-effort for unreachable gear)."""
        node = work.node
        assert work.credential is not None
        try:
            adapter = work.adapter or get_adapter(node.kind)
            session = adapter.open_session(
                host=node.control_address,
                credential=work.credential,
                vrf=getattr(node.executor, "vrf", None),
            )
            reported = adapter.discover_hostname(session)
        except Exception as exc:  # noqa: BLE001 — best-effort teardown
            logger.warning("destroy_hostname_check_failed", node=node.name, error=str(exc))
            return
        if reported != node.hostname:
            run.mismatches.append(
                f"  {node.name} ({node.control_address}): recorded '{node.hostname}', "
                f"reports '{reported}'"
            )

    @staticmethod
    def _attest_or_reload(executor: ManagedSSHExecutor, work: _NodeWork, run: _DestroyRun) -> None:
        """Prove the strict round trip landed; the baseline reload is the HEAL
        path, not the mechanism -- a clean strict teardown is zero-disruption."""
        node, adapter, baseline = work.node, work.adapter, work.baseline
        assert baseline is not None
        try:
            post = adapter.fetch_config_snapshot(executor)
            att = attest_full(post, baseline)
            if not att.ok():
                # Name what didn't come back -- the reload below erases the evidence.
                for line in att.diff_lines:
                    logger.warning("destroy_strict_attestation_diff", node=node.name, diff=line)
                logger.warning(
                    "destroy_strict_attestation_mismatch_reloading",
                    node=node.name,
                    diffs=len(att.diff_lines),
                )
                adapter.apply_replace(executor, baseline)
                if work.desired is not None:
                    elapsed = await_node_ready(executor, adapter, work.desired)
                    logger.info(
                        "destroy_strict_reload_recovered",
                        node=node.name,
                        elapsed_s=round(elapsed, 1),
                    )
        except Exception as exc:
            # A failure to verify (or to heal) is as serious as a
            # verification mismatch -- it must not be swallowed by the
            # per-node best-effort catch-all. Mirrors the permissive round trip.
            run.roundtrip_failures.append(
                f"{node.name}: strict round-trip verification/heal errored: {exc}"
            )

    @staticmethod
    def _roundtrip_check(executor: ManagedSSHExecutor, work: _NodeWork, run: _DestroyRun) -> None:
        """Round-trip-verify the ownership set against the baseline (permissive,
        and linux strict, which used the merge machinery at deploy time)."""
        node, adapter, baseline, desired = work.node, work.adapter, work.baseline, work.desired
        assert baseline is not None and desired is not None
        try:
            post = adapter.fetch_config_snapshot(executor)
            owned_mismatches, unowned_diffs = adapter.scoped_diff(baseline, post, desired)
        except Exception as exc:
            # A failure to verify is as serious as a verification mismatch --
            # it must not be swallowed by the per-node best-effort catch-all.
            run.roundtrip_failures.append(f"{node.name}: round-trip verification errored: {exc}")
            return

        for diff_line in unowned_diffs:
            logger.info("roundtrip_unowned_drift", node=node.name, diff=diff_line)
        run.roundtrip_failures.extend(f"{node.name}: {m}" for m in owned_mismatches)

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _capture_before_snapshots(
        self,
        bound: BoundTopology,
        executors: dict[str, ManagedSSHExecutor],
        adapters: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """Discover versions/interfaces + capture before-state snapshots for each node.

        Returns ``(before_snapshots, credential_refs)``.
        """
        before_snapshots: dict[str, Any] = {}
        credential_refs: dict[str, str] = {}
        for node in bound.nodes:
            if node.name not in executors:
                continue  # ixos: no executor — the traffic generator owns the chassis
            executor = executors[node.name]
            adapter = adapters[node.name]

            # Discover and validate version
            detected = adapter.detect_version(executor)
            warnings = adapter.validate_version(detected, node.nos_version)
            for w in warnings:
                logger.warning("version_validation", node=node.name, warning=w)

            # Discover and validate interfaces
            adapter.discover_interfaces(executor)

            # Capture before snapshot
            iface_configs: dict[str, Any] = {}
            for iface in node.interfaces:
                iface_configs[iface.name] = adapter.capture_interface_config(executor, iface.name)
            global_config = adapter.capture_global_config(executor)
            before_snapshots[node.name] = {
                "interfaces": iface_configs,
                "global": global_config,
            }
            if node.credential_ref:
                credential_refs[node.name] = node.credential_ref
        return before_snapshots, credential_refs

    def _build_deployed_topology(
        self,
        bound: BoundTopology,
        *,
        plan: AddressPlan | None,
        executors: dict[str, ManagedSSHExecutor],
        before_snapshots: dict[str, Any],
        after_snapshots: dict[str, Any],
        credential_refs: dict[str, str],
        observed_hostnames: dict[str, str],
        extra_stash: dict[str, Any] | None = None,
        state: DeploymentState = DeploymentState.DEPLOYED,
    ) -> DeployedTopology:
        """Assemble the final DeployedTopology from all gathered state.

        When *plan* is None (short-circuit path), the plan is derived from L3
        fields already embedded in *bound* via :func:`address_plan_from_bound`.
        *extra_stash* merges additional keys (e.g. ``convergence_policies``,
        ``config_baselines``, ``applied_ops``) into ``platform_stash["physical"]``.
        *state* is ``DEPLOYED`` on a full success, or ``FAILED`` when called
        from a mid-loop exception handler to build a partial topology.
        *observed_hostnames* is the live hostname map from the pre-flight
        drift check; it's stamped onto each DeployedNode so the next deploy
        can check it against what's observed then.
        """
        effective_plan = plan if plan is not None else address_plan_from_bound(bound)
        deployed_nodes = self._build_deployed_nodes(
            bound, effective_plan, executors, observed_hostnames
        )
        deployed_links = [
            DeployedLink(
                src_node=lk.src_node,
                src_port=lk.src_port,
                dst_node=lk.dst_node,
                dst_port=lk.dst_port,
            )
            for lk in bound.links
        ]
        physical_stash: dict[str, Any] = {
            "before_snapshots": before_snapshots,
            "after_snapshots": after_snapshots,
            "credential_refs": credential_refs,
        }
        if extra_stash:
            physical_stash.update(extra_stash)
        return DeployedTopology(
            name=bound.name,
            state=state,
            platform=self._mapping.name,
            deployer="physical",
            deployed_at=datetime.now(timezone.utc).isoformat(),
            nodes=deployed_nodes,
            links=deployed_links,
            measured_bandwidth_gbps=None,
            platform_stash={"physical": physical_stash},
            addressing=declared_addressing_from_bound(
                bound, effective_addressing_source(bound, self._mapping.addressing)
            ),
            bound_source_hash=bound.content_hash(),
            credentials=bound.credentials,
            plugins=bound.plugins,
            site_dir=bound.site_dir,
        )

    @staticmethod
    def _build_deployed_nodes(
        bound: BoundTopology,
        plan: AddressPlan,
        executors: dict[str, ManagedSSHExecutor],
        observed_hostnames: dict[str, str],
    ) -> list[DeployedNode]:
        nodes: list[DeployedNode] = []
        for bnode in bound.nodes:
            if bnode.kind == "ixos":
                # Phase 1 AresONE: no SSH executor — the traffic generator's
                # own controller owns the chassis at workload-run time. Build a degenerate ExecutorConfig
                # (type="ixos") so create_executor() can route appropriately
                # (or be replaced wholesale by Task 8). Interfaces are still
                # synthesized from the plan so downstream consumers see the
                # logical ports.
                ixos_interfaces = [
                    DeployedInterface(
                        name=bi.name,
                        ip=plan.get_ip(bnode.name, bi.name),
                        prefix_len=plan.get_prefix_len(bnode.name, bi.name),
                        peer=bi.peer,
                        peer_port=bi.peer_port,
                        peer_ip=plan.get_ip(bi.peer, bi.peer_port),
                        l1_speed_mode=bi.l1_speed_mode,
                    )
                    for bi in bnode.interfaces
                ]
                ixos_control_address = bnode.host or ""
                ixos_executor_data: dict[str, Any] = {
                    "type": "ixos",
                    "host": ixos_control_address,
                    "credential_ref": bnode.credential_ref,
                }
                nodes.append(
                    DeployedNode(
                        name=bnode.name,
                        role=bnode.role,
                        tier=bnode.tier,
                        group=bnode.group,
                        profile=bnode.profile,
                        kind=bnode.kind,
                        nos_version=bnode.nos_version,
                        fabric_ip=plan.fabric_ip(bnode.name),
                        control_address=ixos_control_address,
                        hostname=observed_hostnames.get(bnode.name),
                        interfaces=ixos_interfaces,
                        executor=ExecutorConfig.model_validate(ixos_executor_data),
                        gnmi=bnode.gnmi,
                        telemetry=bnode.telemetry,
                    )
                )
                continue

            executor = executors[bnode.name]
            fabric_ip: str | None
            if bnode.role == NodeRole.HOST and bnode.interfaces and bnode.interfaces[0].ip:
                fabric_ip = bnode.interfaces[0].ip
            else:
                fabric_ip = plan.fabric_ip(bnode.name)
            control_address = bnode.control_address or bnode.host or ""
            interfaces = [
                DeployedInterface(
                    name=bi.name,
                    ip=plan.get_ip(bnode.name, bi.name),
                    prefix_len=plan.get_prefix_len(bnode.name, bi.name),
                    peer=bi.peer,
                    peer_port=bi.peer_port,
                    peer_ip=plan.get_ip(bi.peer, bi.peer_port),
                    l1_speed_mode=bi.l1_speed_mode,
                )
                for bi in bnode.interfaces
            ]
            executor_data: dict[str, Any] = {
                "type": "ssh",
                "host": executor.host,
                "credential_ref": bnode.credential_ref,
            }
            if bnode.interfaces:
                executor_data["interface"] = bnode.interfaces[0].name
            # else: a link-less host (hosts-only fabric) has no fabric interface;
            # deploy() refused every other link-less node before writing.
            if bnode.vrf is not None:
                executor_data["vrf"] = bnode.vrf
            nodes.append(
                DeployedNode(
                    name=bnode.name,
                    role=bnode.role,
                    tier=bnode.tier,
                    group=bnode.group,
                    profile=bnode.profile,
                    kind=bnode.kind,
                    nos_version=bnode.nos_version,
                    fabric_ip=fabric_ip,
                    control_address=control_address,
                    hostname=observed_hostnames.get(bnode.name),
                    interfaces=interfaces,
                    executor=ExecutorConfig.model_validate(executor_data),
                    gnmi=bnode.gnmi,
                    telemetry=bnode.telemetry,
                )
            )
        return nodes
