"""Validation gates for BoundTopology L3 completeness.

Consumers (deploy, drift-check) call `validate_bound_l3` to fail fast when a
bound on an adopt platform was built but never adopted, or when a switch
interface is missing its IP. See
docs/site/contributing/design/addressing.md#null-l3-gate.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.platform import PlatformMapping
from fabricgym._infrastructure.fabric.deploy_halts import DeployValidationHalt
from fabricgym._infrastructure.fabric.deployers import DEPLOYERS
from fabricgym._infrastructure.fabric.desired_state import bundle_groups
from fabricgym._infrastructure.fabric.nos_registry import capabilities_for_kind

BUNDLE_DEPLOYER = "physical"


class BoundL3Incomplete(DeployValidationHalt):
    """Raised when a bound topology has null L3 fields that the consumer needs.

    A DeployValidationHalt: deploy runs this gate before writing anything.
    """


def validate_bound_l3(bound: BoundTopology, *, addressing_source: str | None = None) -> None:
    """Profile-driven validation. Raises BoundL3Incomplete on any missing field.

    Rules:
    - Every switch BoundInterface must have non-null ip + prefix_len.
    - Every node whose profile.routing includes 'bgp' must have non-null
      bgp_asn + router_id.
    - Hosts with null IP are tolerated (some labs leave host IPs to lab-admin
      tooling outside fabricgym's view).

    When *addressing_source* is ``"none"`` the platform doesn't manage L3
    at all (e.g. L2-only AresONE labs where the traffic generator's own
    controller owns chassis-side IPs at workload-run time); validation short-circuits and accepts the bound
    with null fields.
    """
    if addressing_source == "none":
        return
    issues: list[str] = []
    for node in bound.nodes:
        is_switch = node.role != NodeRole.HOST
        runs_bgp = node.routing is not None and any("bgp" in r for r in node.routing)
        if is_switch:
            for iface in node.interfaces:
                if iface.ip is None or iface.prefix_len is None:
                    issues.append(f"{node.name}:{iface.name} missing IP/prefix_len")
        if runs_bgp:
            if node.bgp_asn is None or node.router_id is None:
                issues.append(f"{node.name} missing BGP identity (asn/router_id)")
    if issues and addressing_source == "allocate":
        raise BoundL3Incomplete(
            "Bound topology has null L3 fields:\n  - "
            + "\n  - ".join(issues)
            + "\n\nAn allocate bound is stamped at build and deploy never allocates: "
            "rebuild the bound with `fabricgym fabric build`."
        )
    if issues:
        raise BoundL3Incomplete(
            "Bound topology has null L3 fields:\n  - "
            + "\n  - ".join(issues)
            + "\n\nIf this fabric is L2-only — hosts addressed by the traffic "
            "generator rather than by fabricgym — then null L3 is CORRECT and "
            "adopting would be wrong. Its platform should carry "
            "`addressing: source: none`, which skips this check entirely; if "
            "it does, this error means the platform file was not resolved "
            "(check the working directory and the fabric library) rather "
            "than that the bound is incomplete."
            "\n\nOtherwise, if the fabric really is L3-managed, populate it: "
            "run `fabricgym fabric adopt --topology <path> --apply` to take "
            "the addresses from the live fabric, or rebuild with a "
            "`source: allocate` platform."
        )


class BundleUnsupported(DeployValidationHalt, ValueError):
    """Raised when parallel VLAN links would bundle but core cannot deploy
    that bundle (wrong deployer or node kind, only one end bundles, or no
    MTU)."""


def validate_bundles(bound: BoundTopology, *, deployer: str) -> None:
    """Refuse a bound whose automatic LACP bundles core cannot deploy.

    A bundle group (two or more parallel VLAN-member links between the same
    two switches) is deployable only by the physical deployer, between two
    sonic nodes, only when both ends form the same group, and only with an
    MTU: a new bundle starts at SONiC's default MTU and SONiC refuses a
    member whose PORT mtu differs, so core must set both. (Member MTUs
    cannot differ: the MTU is per node.) Raises BundleUnsupported naming
    node, peer and links.
    """
    node_map = {n.name: n for n in bound.nodes}
    for node in bound.nodes:
        for peer_name, links in bundle_groups(node, node_map).items():
            where = f"{node.name} -> {peer_name} over {', '.join(links)}"
            peer = node_map.get(peer_name)
            if deployer != BUNDLE_DEPLOYER:
                raise BundleUnsupported(
                    f"parallel VLAN links {where} would bundle (LACP), but the "
                    f"'{deployer}' deployer cannot deploy bundles; use one link or "
                    "a physical platform"
                )
            if (
                not capabilities_for_kind(node.kind).bundles
                or peer is None
                or not capabilities_for_kind(peer.kind).bundles
            ):
                raise BundleUnsupported(
                    f"parallel VLAN links {where} would bundle (LACP), but bundles "
                    f"deploy only between kinds whose driver supports them ({node.name} is "
                    f"'{node.kind}', {peer_name} is '{peer.kind if peer else 'unknown'}')"
                )
            if node.defaults.get("mtu") is None:
                raise BundleUnsupported(
                    f"parallel VLAN links {where} would bundle (LACP), but "
                    f"{node.name} has no mtu; set `mtu` in the fabric's defaults, "
                    "role or node so the bundle and its members match"
                )
            reverse = bundle_groups(peer, node_map).get(node.name, [])
            peer_ifaces = {i.name: i.peer_port for i in node.interfaces if i.name in links}
            if sorted(reverse) != sorted(peer_ifaces.values()):
                raise BundleUnsupported(
                    f"one-sided bundle: {where} would bundle, but {peer_name} does "
                    f"not bundle the same links back to {node.name} (its l2 "
                    "member_links must make them VLAN members too)"
                )


class StrictConvergenceUnsupported(DeployValidationHalt, ValueError):
    """Raised when a switch is set to strict convergence but its kind's driver
    does not support it."""


def validate_strict_convergence(bound: BoundTopology) -> None:
    """Refuse strict convergence on a kind where it would be silently dropped.

    A driver with baseline support (`strict`) takes strict convergence as a
    frozen-baseline replace. A driver that declares desired-state support
    but no baseline support gets core's generic forced convergence over the
    declared scope: strict is honoured there (the documented Linux
    behaviour). A kind with neither (sonic-vm, nxos, unknown kinds) has no
    path that honours strict, so deploying it would be silently permissive:
    refuse it, naming the kind.

    Hosts are skipped: a site-wide `convergence: strict` reaches them too.
    Known gap: because of that skip, an explicit per-node `strict` override
    on a host of such a kind is not refused either.
    """
    for node in bound.nodes:
        if node.convergence != "strict" or node.role == NodeRole.HOST:
            continue
        caps = capabilities_for_kind(node.kind)
        if not (caps.strict or caps.desired_state):
            raise StrictConvergenceUnsupported(
                f"node '{node.name}': strict convergence needs a driver that "
                f"supports it; kind '{node.kind}' does not"
            )


class QosVocabularyUnsupported(DeployValidationHalt, ValueError):
    """Raised when a node requests a `qos:` vocabulary its kind's driver does
    not implement."""


def validate_qos_vocabulary(bound: BoundTopology) -> None:
    """Refuse a node whose `qos:` names a vocabulary its driver cannot render.

    A driver declares the vocabularies it implements in
    `capabilities.qos_vocabularies`; a node requesting one outside that set
    would otherwise deploy with its QoS silently absent. Raises
    QosVocabularyUnsupported naming node, kind and vocabulary.
    """
    for node in bound.nodes:
        if node.qos is None:
            continue
        supported = capabilities_for_kind(node.kind).qos_vocabularies
        if node.qos not in supported:
            raise QosVocabularyUnsupported(
                f"node '{node.name}': kind '{node.kind}' does not implement the "
                f"qos vocabulary '{node.qos}' (its driver supports: "
                f"{', '.join(sorted(supported)) or 'none'})"
            )


class CounterPollUnsupported(DeployValidationHalt, ValueError):
    """Raised when a node's `counter_poll:` asks for something its kind's
    driver cannot do: no counter polling at all, a group it does not set, or
    an interval outside the range it accepts."""


def validate_counter_poll(bound: BoundTopology) -> None:
    """Refuse a node whose `counter_poll:` its driver cannot honour.

    A driver declares the intervals it accepts in
    `capabilities.counter_poll_ranges_ms`. A node asking for polling on a kind
    with no ranges, for a group the kind does not list, or for a value outside
    the group's inclusive range would otherwise deploy with the setting
    silently absent or rejected by the device. Raises CounterPollUnsupported
    naming the node and, for a bad value, the group, value and range.
    """
    for node in bound.nodes:
        if node.counter_poll is None:
            continue
        ranges = capabilities_for_kind(node.kind).counter_poll_ranges_ms
        if not ranges:
            raise CounterPollUnsupported(
                f"node '{node.name}': kind '{node.kind}' cannot set counter polling"
            )
        for group, value in node.counter_poll.model_dump().items():
            if value is None:
                continue
            if group not in ranges:
                raise CounterPollUnsupported(
                    f"node '{node.name}': kind '{node.kind}' cannot set {group} "
                    f"(its driver sets: {', '.join(sorted(ranges))})"
                )
            low, high = ranges[group]
            if not low <= value <= high:
                raise CounterPollUnsupported(
                    f"node '{node.name}': {group} {value} is outside the range "
                    f"{low}\u2013{high} ms that kind '{node.kind}' accepts"
                )


class _NamedKind(Protocol):
    name: str
    kind: str


def check_kinds_mapped(nodes: Iterable[_NamedKind], platform: PlatformMapping) -> None:
    """Refuse, at build and again at containerlab deploy, a node whose kind has
    no kind mapping on its platform (the file's own, or one an installed NOS
    plugin contributes for the platform's deployer). Without one the
    containerlab renderer would emit the node with no containerlab kind and
    no image.

    Only a deployer whose `deployers.DeployerDefinition.realizes_nodes_from_kind_mappings`
    is set refuses (containerlab); the field says why the others do not. A
    platform whose deployer this install does not provide is left to the
    deployer registry, which refuses it with its own fix.

    Raises ValueError naming the node, the kind, the platform and its deployer.
    """
    deployer = platform.deployer_name
    definition = DEPLOYERS.get(deployer)
    if definition is None or not definition.realizes_nodes_from_kind_mappings:
        return
    for node in nodes:
        if node.kind in platform.kind_mappings:
            continue
        raise ValueError(
            f"node '{node.name}' (kind '{node.kind}') has no kind mapping on platform "
            f"'{platform.name}' (deployer '{deployer}'). NOS plugins contribute mappings "
            f"by deployer, not platform name: install a NOS plugin that maps "
            f"'{node.kind}' for deployer '{deployer}', or add a '{node.kind}' entry to "
            f"the platform file's kind_mappings"
        )
