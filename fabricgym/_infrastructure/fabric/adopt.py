"""topology adopt orchestration: probe live state, diff against bound, apply.

See docs/site/contributing/design/addressing.md#adopt-mechanics.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from fabricgym._domain.fabric.bound import BoundNode, BoundTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.fabric.host_discovery import probe_host_all_interface_l3
from fabricgym._infrastructure.fabric.managed_ssh import ManagedSSHExecutor


@dataclass(frozen=True)
class IfaceL3Change:
    before: tuple[str, int] | None  # (ip, prefix_len)
    after: tuple[str, int] | None


@dataclass(frozen=True)
class BgpChange:
    before: tuple[int, str] | None  # (asn, router_id)
    after: tuple[int, str] | None


@dataclass
class AdoptDiff:
    iface_changes: dict[tuple[str, str], IfaceL3Change] = field(default_factory=dict)
    bgp_changes: dict[str, BgpChange] = field(default_factory=dict)

    def is_empty(self) -> bool:
        return not self.iface_changes and not self.bgp_changes


def compute_adopt_diff(*, existing: BoundTopology, discovered: BoundTopology) -> AdoptDiff:
    """Return the diff between an on-disk bound and a freshly-discovered one.

    Both arguments must have the same shape (same node names + interface names);
    only L3/BGP fields are compared.
    """
    diff = AdoptDiff()

    discovered_nodes = {n.name: n for n in discovered.nodes}
    for ex_node in existing.nodes:
        disc_node = discovered_nodes.get(ex_node.name)
        if disc_node is None:
            continue  # shape mismatch — handled by validation, not diff

        # Per-interface L3
        disc_ifaces = {i.name: i for i in disc_node.interfaces}
        for ex_iface in ex_node.interfaces:
            disc_iface = disc_ifaces.get(ex_iface.name)
            if disc_iface is None:
                continue
            before: tuple[str, int] | None = (
                (ex_iface.ip, ex_iface.prefix_len)  # type: ignore[misc]
                if ex_iface.ip is not None and ex_iface.prefix_len is not None
                else None
            )
            after: tuple[str, int] | None = (
                (disc_iface.ip, disc_iface.prefix_len)  # type: ignore[misc]
                if disc_iface.ip is not None and disc_iface.prefix_len is not None
                else None
            )
            if before != after:
                diff.iface_changes[(ex_node.name, ex_iface.name)] = IfaceL3Change(
                    before=before,
                    after=after,
                )

        # Per-node BGP
        ex_bgp: tuple[int, str] | None = (
            (ex_node.bgp_asn, ex_node.router_id)  # type: ignore[misc]
            if ex_node.bgp_asn is not None and ex_node.router_id is not None
            else None
        )
        disc_bgp: tuple[int, str] | None = (
            (disc_node.bgp_asn, disc_node.router_id)  # type: ignore[misc]
            if disc_node.bgp_asn is not None and disc_node.router_id is not None
            else None
        )
        if ex_bgp != disc_bgp:
            diff.bgp_changes[ex_node.name] = BgpChange(before=ex_bgp, after=disc_bgp)

    return diff


def allocate_conflicts(diff: AdoptDiff) -> AdoptDiff:
    """The part of *diff* that is live L3 differing from the bound.

    A change whose live side is unset (``after is None``) is a fresh interface
    or node, not a conflict: an allocate deploy is meant to configure it.
    """
    return AdoptDiff(
        iface_changes={k: c for k, c in diff.iface_changes.items() if c.after is not None},
        bgp_changes={k: c for k, c in diff.bgp_changes.items() if c.after is not None},
    )


def probe_node(
    node: BoundNode,
    *,
    executor: ManagedSSHExecutor,
    adapter,
    is_host: bool,
) -> BoundNode:
    """Return a copy of *node* with discovered L3/BGP populated.

    Issues exactly **two** SSH round-trips per node: one to fetch the full
    address table (host: ``ip -j -4 addr show``; switch: adapter's bulk
    method, e.g. SONiC's single ``sonic-cfggen --print-data``), then one
    for BGP identity. Each ``ManagedSSHExecutor.execute_single`` opens a
    fresh SSH session; on switches with slow login shells a session setup
    is several seconds, so iterating per-interface (the prior shape) made
    L3 adoption against a 64-port leaf take minutes.
    """
    if is_host:
        all_l3 = probe_host_all_interface_l3(executor)
    else:
        all_l3 = adapter.discover_all_interface_l3(executor)
    new_ifaces = [
        iface.model_copy(
            update={
                "ip": (all_l3.get(iface.name) or (None, None))[0],
                "prefix_len": (all_l3.get(iface.name) or (None, None))[1],
            }
        )
        for iface in node.interfaces
    ]
    bgp = adapter.discover_bgp_identity(executor)
    return node.model_copy(
        update={
            "interfaces": new_ifaces,
            "bgp_asn": bgp.asn if bgp else None,
            "router_id": bgp.router_id if bgp else None,
        }
    )


class AdoptProbeError(RuntimeError):
    """A probe call failed against a specific node. The wrapped cause carries
    the underlying paramiko/SSH error; ``node_name`` and ``host`` make the
    failure attributable for the caller's error message."""

    def __init__(self, *, node_name: str, host: str, cause: BaseException) -> None:
        self.node_name = node_name
        self.host = host
        self.cause = cause
        super().__init__(f"adopt probe failed on '{node_name}' ({host}): {cause}")


def probe_all(
    bound: BoundTopology,
    *,
    executors: dict,
    adapters: dict,
    on_node_start: Callable[[str, str], None] | None = None,
    on_node_done: Callable[[str, str, float], None] | None = None,
) -> BoundTopology:
    """Probe every node in *bound* and return a fully-populated copy.

    Fail-fast: the first per-node probe error halts iteration and raises
    :class:`AdoptProbeError` with the failing node's identity attached, so
    the caller can stop before flooding additional switches with auth
    attempts (which on most SSH daemons trip ``MaxAuthTries`` after ~6
    rejections and pollute the audit log).

    Optional callbacks let the CLI emit progress without this module
    needing to know about rich/console output. They fire with
    ``(node_name, host)`` at start and ``(node_name, host, elapsed_s)``
    on success; skipped (kind=ixos) nodes don't fire either.
    """
    import time

    new_nodes = []
    for node in bound.nodes:
        if node.name not in executors:
            # kind=ixos (Phase 1 AresONE chassis): no SSH executor was
            # created. Keep the bound node as-is so compute_adopt_diff
            # treats it as unchanged.
            new_nodes.append(node)
            continue
        is_host = node.role == NodeRole.HOST
        host = executors[node.name].host
        if on_node_start is not None:
            on_node_start(node.name, host)
        started = time.monotonic()
        try:
            probed = probe_node(
                node,
                executor=executors[node.name],
                adapter=adapters[node.name],
                is_host=is_host,
            )
        except Exception as exc:
            raise AdoptProbeError(
                node_name=node.name,
                host=host,
                cause=exc,
            ) from exc
        elapsed = time.monotonic() - started
        if on_node_done is not None:
            on_node_done(node.name, host, elapsed)
        new_nodes.append(probed)
    return bound.model_copy(update={"nodes": new_nodes})
