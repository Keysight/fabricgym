"""DriftChecker: deploy-time LLDP verification that bound and cable plant agree.

Called by PhysicalPlatformDeployer between executor setup and config push.
Gated on bound.platform == "physical" — virtual platforms bypass it entirely.

Three checks (check 3 is opt-in):

1. Hostname check — each node's `hostname` command must report a value whose
   first label (lowercased) matches the first label of the bound node's
   `host` (nodes bound by IP literal are accepted and recorded). This ties
   the bound's logical node to the physical identity the switch advertises.
2. LLDP neighbor check — for every declared BoundLink, each endpoint's
   probe_peer_topology must report the other as its neighbor on the
   declared port. Asymmetric entries, missing peers, and wrong-peer
   neighbors are all hard failures. Unexpected neighbors on undeclared
   ports are ignored.
3. L3 IP check (opt-in via ``address_plan``) — for every switch-side
   endpoint of every BoundLink, the configured IP/prefix on the switch
   must match the addresses the bound topology carries for that link
   (stamped at build, or adopted from the devices). Catches the
   "L3 typo on a manually-configured switch where the cable plant matches
   but the IPs don't" bug class.

A DeployedTopology is not constructed here — drift check either returns
silently (no drift) or raises DriftError (drift, deploy is aborted).

``verify_desired`` is a separate, read-only entry point: it diffs the L2/
QoS/interface desired state (the same NodeDesiredState the deploy path
would apply) against live state and returns a list of human-readable
drift lines instead of raising, so the CLI can report drift without a
deploy in flight.

``verify_attestation`` is the read-only twin of the deploy-time strict
attestation: given the render anchors a prior deploy stashed, it re-renders
each strict SONiC node's whole-file target and diffs it against the live
config_db, surfacing out-of-scope drift the owned-scope check cannot see.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog

from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.site import is_ip_literal
from fabricgym._infrastructure.fabric.addressing import address_plan_from_bound
from fabricgym._infrastructure.fabric.bundles import resolve_bundles
from fabricgym._infrastructure.fabric.desired_state import build_desired_states
from fabricgym._infrastructure.fabric.nos_registry import capabilities_for_kind
from fabricgym._infrastructure.fabric.state_diff import compute_state_diff, driver_overlays

if TYPE_CHECKING:
    from fabricgym._infrastructure.fabric.addressing import AddressPlan
    from fabricgym._infrastructure.fabric.managed_ssh import ManagedSSHExecutor
    from fabricgym._infrastructure.fabric.nos_adapter import NOSAdapter

logger = structlog.get_logger(__name__)


class DriftError(ValueError):
    """Pre-flight drift: the live lab disagrees with the bound topology.

    Subclasses ValueError so existing ``except ValueError`` call sites (the
    drift-check CLI) keep working; the deploy CLI catches this specifically
    to print the message without a traceback.

    Since: v1.0.0
    """


def _normalize_sysname(raw: str) -> str:
    """First DNS label, lowercased. Matches PhysicalInventory key invariant."""
    return raw.split(".", 1)[0].strip().lower()


class DriftChecker:
    """Hostname + LLDP neighbor + (opt-in) L3 IP verification for physical deploys."""

    def verify(
        self,
        bound: BoundTopology,
        executors: dict[str, ManagedSSHExecutor],
        adapters: dict[str, NOSAdapter],
        address_plan: AddressPlan | None = None,
    ) -> dict[str, str]:
        """Run all checks; raise DriftError on any drift.

        Returns the observed hostname (normalized first label) per
        SSH-capable node — the deploy path records these into
        ``DeployedNode.hostname``. *executors* and *adapters* are keyed by
        BoundNode.name. The deployer builds both before calling verify.
        *address_plan* is opt-in: when passed, an L3 cross-check runs after
        hostname + LLDP. Existing deploy-path callers don't pass it (their
        pre-flight runs before allocation), so they get no behavior change.
        """
        observed = self._check_hostnames(bound, executors, adapters)
        self._check_lldp_neighbors(bound, executors, adapters)
        if address_plan is not None:
            self._check_l3_ips(bound, executors, adapters, address_plan)
        return observed

    def verify_desired(
        self,
        bound: BoundTopology,
        executors: dict[str, ManagedSSHExecutor],
        adapters: dict[str, NOSAdapter],
    ) -> list[str]:
        """Desired-state (L2/QoS/interface) drift check for sonic/linux nodes.

        Read-only: rebuilds the same NodeDesiredState the deploy path would
        apply, discovers the live scope, and diffs. Every resulting op
        (owned-and-absent) or conflict (owned-and-different) becomes one
        human-readable line; an empty list means no drift. Nodes with no
        executor (e.g. filtered out upstream, or kind: ixos) are skipped.
        """
        plan = address_plan_from_bound(bound)
        desired_states = build_desired_states(bound, plan)

        drift_entries: list[str] = []
        for node_name, desired in desired_states.items():
            if node_name not in executors:
                continue
            executor = executors[node_name]
            adapter = adapters[node_name]
            live = adapter.discover_desired_scope(executor, desired)
            desired = resolve_bundles(desired, live)
            diff = compute_state_diff(desired, live, overlays=driver_overlays(adapter, desired))
            for op in diff.ops:
                drift_entries.append(
                    f"{node_name}: {op.table} {op.key} live=absent desired={op.after}"
                )
            for conflict in diff.conflicts:
                drift_entries.append(
                    f"{node_name}: {conflict.object} live={conflict.live} "
                    f"desired={conflict.desired}"
                )
        return drift_entries

    def verify_attestation(
        self,
        bound: BoundTopology,
        executors: dict[str, ManagedSSHExecutor],
        adapters: dict[str, NOSAdapter],
        deploy_baselines: dict[str, Any],
    ) -> list[str]:
        """Full-file attestation drift for strict SONiC nodes with a stashed
        deploy baseline. Read-only twin of the deploy-time strict attestation
        (docs/site/contributing/design/desired-state-deploy.md#drift-check) -- same renderer, same differ, so
        drift output and deploy attestation can never disagree."""
        from fabricgym._infrastructure.fabric.attestation import attest_full

        plan = address_plan_from_bound(bound)
        desired_states = build_desired_states(bound, plan)
        lines: list[str] = []
        for node in bound.nodes:
            if (
                node.convergence != "strict"
                or not capabilities_for_kind(node.kind).strict
                or node.name not in executors
                or node.name not in desired_states
                or node.name not in deploy_baselines
            ):
                continue
            adapter = adapters[node.name]
            desired = desired_states[node.name]
            live = adapter.fetch_config_snapshot(executors[node.name])
            if desired.bundles:
                # Same resolution as the deploy: names follow the live bundles.
                desired = resolve_bundles(desired, adapter.scope_from_snapshot(live, desired))
            target = adapter.render_replace_config(deploy_baselines[node.name], desired)
            att = attest_full(live, target)
            lines.extend(f"{node.name}: {line}" for line in att.diff_lines)
        return lines

    def _check_hostnames(
        self,
        bound: BoundTopology,
        executors: dict[str, ManagedSSHExecutor],
        adapters: dict[str, NOSAdapter],
    ) -> dict[str, str]:
        # The bound's logical name (e.g. "spine1") rarely matches a switch's
        # physical hostname; the matcher binds the logical node to a physical
        # FQDN via ``BoundNode.host``. The check is "did we SSH to the box we
        # think we did" — compare the reported hostname to the first label of
        # ``node.host`` (which the inventory cascade populates).
        mismatches: list[tuple[str, str, str]] = []
        observed_map: dict[str, str] = {}
        for node in bound.nodes:
            if not node.host:
                # Caller is expected to have filtered host-less nodes already
                # (drift-check CLI does). Defensive skip otherwise.
                continue
            if node.name not in executors:
                # kind: ixos siblings have no executor (the traffic
                # generator's own controller owns the chassis at
                # workload-run time, so fabricgym never SSHes the AresONE
                # to ask its hostname). Skip silently — the LLDP check below
                # still verifies the link from the peer leaf's side, which
                # is the authoritative drift signal for chassis links.
                continue
            executor = executors[node.name]
            reported = adapters[node.name].discover_hostname(executor)
            observed_map[node.name] = reported
            if is_ip_literal(node.host):
                # IP-only binding: no expected sysname — accept and record.
                # The LLDP check still verifies the cable plant; destroy and
                # the next deploy compare against the recorded value.
                logger.info("drift_hostname_accepted_ip_bound", node=node.name, observed=reported)
                continue
            expected = _normalize_sysname(node.host)
            if reported != expected:
                mismatches.append((node.name, expected, reported))

        if mismatches:
            lines = "\n".join(
                f"  {name} (host '{expected}'): switch reports '{observed}'"
                for name, expected, observed in mismatches
            )
            raise DriftError(
                f"Hostname mismatch on {len(mismatches)} of {len(bound.nodes)} nodes:\n"
                f"{lines}\n\n"
                "The bound's host binding points at a switch whose `hostname` is "
                "different. Either the matcher chose the wrong physical switch, or "
                "a switch was renamed since the inventory was captured. Update "
                "the inventory's `host` fields to match the renamed switch (or "
                "fix the switch's hostname) and rebuild."
            )
        return observed_map

    def _check_lldp_neighbors(
        self,
        bound: BoundTopology,
        executors: dict[str, ManagedSSHExecutor],
        adapters: dict[str, NOSAdapter],
    ) -> None:
        # Build a logical-name → expected-physical-sysname map. LLDP reports
        # physical hostnames; the bound stores logical names. Translate via
        # ``BoundNode.host`` (first label) so the comparison is apples-to-apples.
        # IP-bound nodes have no derivable sysname: they go in ``ip_bound``
        # instead, and links toward them are checked port-only.
        physical_sysname_for: dict[str, str] = {}
        ip_bound: set[str] = set()
        for node in bound.nodes:
            if not node.host:
                continue
            if is_ip_literal(node.host):
                ip_bound.add(node.name)
                continue
            physical_sysname_for[node.name] = _normalize_sysname(node.host)

        # Links toward lldp_advisory nodes (profile-declared, e.g. emulator
        # chassis fanouts that only report LLDP once the first workload
        # session establishes them) warn instead of failing.
        advisory_peers = {n.name for n in bound.nodes if n.lldp_advisory}

        linked = {link.src_node for link in bound.links} | {link.dst_node for link in bound.links}
        peer_maps: dict[str, dict[str, object]] = {}
        # Each node's {advertised LLDP port id: interface} map; a neighbor
        # reports this node's ports by what it advertises (SONiC: the alias).
        port_aliases: dict[str, dict[str, str]] = {}
        for node in bound.nodes:
            if node.name not in linked:
                continue  # no links: no cabling to check, and no sudo lldpctl
            if node.name not in executors:
                # kind: ixos siblings have no executor. Skip peer discovery
                # for the chassis side — the switch-side LLDP from the peer
                # leaf (run a few lines below) already verifies the link.
                # The error path names the bound sibling (e.g. "host1") so
                # the operator can locate the failing template-host directly.
                continue
            executor = executors[node.name]
            adapter = adapters[node.name]
            peer_maps[node.name] = adapter.discover_peer_topology(executor)  # type: ignore[assignment]
            port_aliases[node.name] = adapter.discover_port_aliases(executor)

        drift_entries: list[str] = []
        for link in bound.links:
            # Either endpoint may have been skipped (ixos / no executor). Only
            # run the per-endpoint check when we have its peer map.
            if link.src_node in peer_maps:
                a_drift = self._check_endpoint(
                    local_node=link.src_node,
                    local_port=link.src_port,
                    expected_peer=link.dst_node,
                    expected_peer_sysname=physical_sysname_for.get(link.dst_node),
                    expected_peer_port=link.dst_port,
                    peer_map=peer_maps[link.src_node],
                    peer_ip_bound=link.dst_node in ip_bound,
                    peer_port_aliases=port_aliases.get(link.dst_node, {}),
                )
                if a_drift:
                    if link.dst_node in advisory_peers:
                        logger.warning("drift_lldp_advisory_link", detail=a_drift)
                    else:
                        drift_entries.append(a_drift)

            if link.dst_node in peer_maps:
                b_drift = self._check_endpoint(
                    local_node=link.dst_node,
                    local_port=link.dst_port,
                    expected_peer=link.src_node,
                    expected_peer_sysname=physical_sysname_for.get(link.src_node),
                    expected_peer_port=link.src_port,
                    peer_map=peer_maps[link.dst_node],
                    peer_ip_bound=link.src_node in ip_bound,
                    peer_port_aliases=port_aliases.get(link.src_node, {}),
                )
                if b_drift:
                    if link.src_node in advisory_peers:
                        logger.warning("drift_lldp_advisory_link", detail=b_drift)
                    else:
                        drift_entries.append(b_drift)

        if drift_entries:
            lines = "\n".join(f"  - {entry}" for entry in drift_entries)
            raise DriftError(
                f"LLDP drift on {len(drift_entries)} endpoint(s):\n"
                f"{lines}\n\n"
                "The cable plant disagrees with the bound. Run "
                "`fabricgym fabric discover <name> --site <site> --credentials <store> --apply` "
                "and rebuild."
            )

    @staticmethod
    def _check_endpoint(
        local_node: str,
        local_port: str,
        expected_peer: str,
        expected_peer_sysname: str | None,
        expected_peer_port: str,
        peer_map: dict,
        peer_ip_bound: bool = False,
        peer_port_aliases: dict[str, str] | None = None,
    ) -> str | None:
        """Return a human-readable drift description, or None if the endpoint is correct.

        *expected_peer* is the logical name (BoundNode.name); it's used in error
        messages so the operator can locate the link in the bound. The actual
        comparison uses *expected_peer_sysname* (the physical hostname the matcher
        bound to that logical node), since LLDP reports physical hostnames.
        *peer_port_aliases* is the expected peer's ``{alias: interface}`` map:
        the reported port is translated through it before comparing.
        """
        peer = peer_map.get(local_port)
        if peer is None:
            return (
                f"{local_node}:{local_port} has no LLDP neighbor "
                f"(bound expected {expected_peer}:{expected_peer_port})"
            )
        observed_sysname = _normalize_sysname(peer.sysname)
        # The neighbor reports the expected peer's port by what that peer
        # advertises; its own alias map turns an alias back into the interface.
        observed_port = (peer_port_aliases or {}).get(peer.port_id, peer.port_id)
        if peer_ip_bound:
            # The peer is bound by bare IP, so its LLDP sysname can't be
            # predicted — verify the port only.
            if observed_port != expected_peer_port:
                return (
                    f"{local_node}:{local_port} reports {observed_sysname}:{observed_port}, "
                    f"bound expected {expected_peer} (ip-bound):{expected_peer_port}"
                )
            return None
        if expected_peer_sysname is None:
            # The logical peer has no host binding — treat as drift so it
            # surfaces; otherwise we'd silently accept any neighbor.
            return (
                f"{local_node}:{local_port} expected peer {expected_peer} but "
                f"that node has no host binding (matcher gap)"
            )
        if observed_sysname != expected_peer_sysname or observed_port != expected_peer_port:
            return (
                f"{local_node}:{local_port} reports {observed_sysname}:{observed_port}, "
                f"bound expected {expected_peer} ({expected_peer_sysname}):{expected_peer_port}"
            )
        return None

    def _check_l3_ips(
        self,
        bound: BoundTopology,
        executors: dict[str, ManagedSSHExecutor],
        adapters: dict[str, NOSAdapter],
        plan: AddressPlan,
    ) -> None:
        """For every switch-side endpoint of every BoundLink, compare the
        configured IP/prefix to the allocator plan. Host-side endpoints are
        skipped (operator-managed). Endpoints the plan doesn't cover are
        skipped with a warning, not raised.

        Each switch gets exactly one bulk address-table fetch via
        ``adapter.discover_all_interface_l3``; the per-endpoint loop then
        looks up the result in-memory. The prior shape opened one SSH
        session per endpoint (~N per switch), which on slow-login devices
        added many seconds per port.
        """
        node_map = {n.name: n for n in bound.nodes}
        l3_tables: dict[str, dict[str, tuple[str, int]]] = {}
        drift_entries: list[str] = []

        for link in bound.links:
            for local_node, local_port, peer_node, peer_port in (
                (link.src_node, link.src_port, link.dst_node, link.dst_port),
                (link.dst_node, link.dst_port, link.src_node, link.src_port),
            ):
                node = node_map.get(local_node)
                if node is None or node.role == NodeRole.HOST:
                    continue
                if local_node not in executors:
                    # kind: ixos chassis siblings have no executor; their L3
                    # is configured out-of-band by the traffic generator's own
                    # controller at workload-run time
                    # and fabricgym cannot read it back. The peer leaf's
                    # switch-side IP (checked on the other iteration of this
                    # loop) is the drift signal we own.
                    continue
                expected_ip = plan.get_ip(local_node, local_port)
                expected_prefix = plan.get_prefix_len(local_node, local_port)
                if expected_ip is None or expected_prefix is None:
                    logger.warning(
                        "l3_drift_check_skip_no_plan",
                        node=local_node,
                        port=local_port,
                    )
                    continue
                if local_node not in l3_tables:
                    l3_tables[local_node] = adapters[local_node].discover_all_interface_l3(
                        executors[local_node]
                    )
                actual = l3_tables[local_node].get(local_port)
                if actual is None:
                    drift_entries.append(
                        f"{local_node}:{local_port} expected "
                        f"{expected_ip}/{expected_prefix} (peer "
                        f"{peer_node}:{peer_port}); switch reports "
                        "no IPv4 configured"
                    )
                    continue
                actual_ip, actual_prefix = actual
                if actual_ip != expected_ip or actual_prefix != expected_prefix:
                    drift_entries.append(
                        f"{local_node}:{local_port} expected "
                        f"{expected_ip}/{expected_prefix} (peer "
                        f"{peer_node}:{peer_port}); switch reports "
                        f"{actual_ip}/{actual_prefix}"
                    )

        if drift_entries:
            lines = "\n".join(f"  - {entry}" for entry in drift_entries)
            raise DriftError(
                f"L3 IP drift on {len(drift_entries)} endpoint(s):\n"
                f"{lines}\n\n"
                "The switch's configured interface IP disagrees with the "
                "allocator's plan. Either the switch was hand-configured with "
                "a typo (cable plant is correct but IPs are swapped), or the "
                "binding/allocator inputs changed since the deploy that wrote "
                "those IPs. Fix the switch (or rerun deploy) and re-check."
            )
