"""switch-link: shut a switch's ports through its driver, and bring them back up."""

from __future__ import annotations

import json
import time
from contextlib import AbstractContextManager, ExitStack
from typing import TYPE_CHECKING, Any, Callable, Optional

from fabricgym._domain.impairments.registry import (
    ActionRecord,
    ImpairmentDefinition,
    TargetResult,
)
from fabricgym._infrastructure.fabric.nos_adapter import NotSupportedByDriver

if TYPE_CHECKING:
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.fabric.deployed import DeployedTopology
    from fabricgym._domain.impairments.registry import ImpairmentContext
    from fabricgym._domain.impairments.spec import ImpairmentSpec

# Verify's port deadline, in seconds, counted from the start of `verify`.
VERIFY_TIMEOUT_S = 15.0
# Verify's bundle deadline: a port-channel re-forms through LACP, which is slower
# than carrier. Also counted from the start of `verify`, so the longest wait
# verify can take is the larger of the two; the definition declares that.
BUNDLE_VERIFY_TIMEOUT_S = 60.0
# How often verify re-reads the ports it is waiting on, in seconds.
POLL_S = VERIFY_TIMEOUT_S / 150

Connect = Callable[[str], "AbstractContextManager[tuple[Any, Any]]"]


def _peers_of(topology: "DeployedTopology", node: str) -> dict[str, tuple[str, str]]:
    """The link table's far end of each of `node`'s ports: port -> (peer node, peer port)."""
    peers: dict[str, tuple[str, str]] = {}
    for link in topology.links:
        if link.src_node == node:
            peers[link.src_port] = (link.dst_node, link.dst_port)
        if link.dst_node == node:
            peers[link.dst_port] = (link.src_node, link.src_port)
    return peers


def _slim(topology: "DeployedTopology", node: str) -> "DeployedTopology":
    """Only what reaching `node` and its peers takes, so a restore spec stays small.

    The nodes keep their executors, which name credentials by `credential_ref`
    only; no secret is embedded.
    """
    keep = {node} | {peer for peer, _ in _peers_of(topology, node).values()}
    return topology.model_copy(
        update={
            "nodes": [n for n in topology.nodes if n.name in keep],
            "links": [link for link in topology.links if node in (link.src_node, link.dst_node)],
            "platform_stash": {},
            "addressing": None,
            "plugins": {},
            "measured_bandwidth_gbps": None,
            "site_dir": None,
            "credentials": None,
        }
    )


class SwitchLink:
    """Admin-down a node's ports through its driver; restore only those that were up."""

    def __init__(
        self,
        topology: "DeployedTopology",
        node: str,
        interfaces: list[str],
        admin_up: Optional[list[str]] = None,
        *,
        credentials: "Optional[CredentialStore]" = None,
        connect: Optional[Connect] = None,
        verify_timeout_s: float = VERIFY_TIMEOUT_S,
        poll_s: float = POLL_S,
        bundles: Optional[dict[str, list[str]]] = None,
        bundle_timeout_s: float = BUNDLE_VERIFY_TIMEOUT_S,
        bundles_unknown: Optional[str] = None,
    ) -> None:
        self._topology = _slim(topology, node)
        self.node = node
        self.interfaces = list(interfaces)
        self._admin_up = None if admin_up is None else list(admin_up)
        self._credentials = credentials
        self._connect = connect or self._default_connect
        self._verify_timeout = verify_timeout_s
        self._poll = poll_s
        # Bundles (name -> members) that were healthy before inject and so are
        # waited on after restore; None means not read yet.
        self._bundles = None if bundles is None else {b: list(m) for b, m in bundles.items()}
        self._bundle_timeout = bundle_timeout_s
        # Why the bundles could not be read, when the driver does not support it.
        self._bundles_unknown = bundles_unknown
        # Whether each peer port had gone oper-down when restore began, and
        # whether it was back in its prior state when verify finished.
        self.peer_followed_down: dict[str, bool] = {}
        self.peer_followed_up: dict[str, bool] = {}

    def _default_connect(self, node: str) -> "AbstractContextManager[tuple[Any, Any]]":
        from fabricgym._application.fabric_facade import node_driver
        from fabricgym._domain.fabric.credentials import CredentialStore

        # An empty store lets node_driver name a missing credential only for a
        # node that needs one (containerlab nodes use none).
        return node_driver(self._topology, node, self._credentials or CredentialStore({}))

    def prepare(self) -> None:
        """Read which ports are admin-up and which bundles are healthy, read-only.

        Makes restore_spec() self-sufficient. Only the bundles that are healthy
        now are kept: one already degraded was not broken by this impairment.
        """
        if self._admin_up is None:
            with self._connect(self.node) as (driver, session):
                states = {s.port: s for s in driver.oper_state(session, self.interfaces)}
            missing = [p for p in self.interfaces if p not in states]
            if missing:
                raise RuntimeError(
                    f"{self.node}: driver returned no state for {', '.join(missing)}"
                )
            self._admin_up = [p for p in self.interfaces if states[p].admin_up]
        if self._bundles is None:
            self._read_bundles()

    def _read_bundles(self) -> None:
        with self._connect(self.node) as (driver, session):
            try:
                found = driver.bundles_of(session, self.interfaces)
            except NotSupportedByDriver as exc:
                self._bundles = {}
                self._bundles_unknown = str(exc)
                return
            self._bundles = {
                name: list(members)
                for name, members in found.items()
                if not driver.bundle_problems(session, {name: members})
            }

    def _set(self, ports: list[str], up: bool, what: str) -> ActionRecord:
        started = time.time_ns()
        with self._connect(self.node) as (driver, session):
            changes = driver.set_admin_state(session, ports, up)
        got = sorted(c.port for c in changes)
        if got != sorted(ports):
            raise RuntimeError(
                f"{self.node}: asked to set {', '.join(ports)} {what}, driver reported "
                f"{', '.join(got) or 'nothing'}"
            )
        per_target = {
            c.port: TargetResult(started, int(c.completed_at.timestamp() * 1e9), True, what)
            for c in changes
        }
        completed = max([t.completed_ns for t in per_target.values()] + [started])
        return ActionRecord(started, completed, what, per_target)

    def inject(self) -> ActionRecord:
        self.prepare()
        return self._set(self.interfaces, False, "down")

    def restore(self) -> ActionRecord:
        """Bring back the ports that were admin-up, after noting whether their peers went down.

        The peers have had the whole hold to follow, so the snapshot is read
        once, just before the ports come up. It never stops the restore: a
        peer that cannot be read is recorded as unreadable with its reason.
        """
        down: dict[str, bool] = {}
        unreadable: dict[str, str] = {}
        try:
            with ExitStack() as stack:
                peer_ports = self._peer_ports(self.interfaces)
                readers = self._open_peers(stack, peer_ports, unreadable)
                oper = self._read_peers(readers, peer_ports, unreadable, strict=False)
            down = {key: not is_up for key, is_up in oper.items()}
        except Exception as exc:  # noqa: BLE001 - restore must not be blocked by a peer read
            unreadable["*"] = f"{type(exc).__name__}: {exc}"
        self.peer_followed_down = down
        ports = (
            self.interfaces
            if self._admin_up is None
            else [p for p in self.interfaces if p in self._admin_up]
        )
        if ports:
            record = self._set(ports, True, "up")
        else:
            now = time.time_ns()
            record = ActionRecord(now, now, "left down (were down before inject)")
        detail: dict[str, Any] = {"action": record.detail, "peer_followed_down": down}
        if unreadable:
            detail["peers_unreadable"] = unreadable
        return ActionRecord(
            record.started_ns,
            record.completed_ns,
            json.dumps(detail, sort_keys=True),
            record.per_target,
        )

    def verify(self) -> ActionRecord:
        """Wait for the node's ports, and their peers, to show their prior oper state.

        Called after `restore()`: ports that were admin-up must be oper up,
        the others oper down. A node port that has not got there by the
        deadline raises `TimeoutError`; a peer port that has not only
        records `False` in `peer_followed_up`.
        """
        started = time.time_ns()
        want = {p: self._admin_up is None or p in self._admin_up for p in self.interfaces}
        peer_ports = self._peer_ports(self.interfaces)
        t0 = time.monotonic()
        deadline = t0 + self._verify_timeout
        bundle_deadline = t0 + self._bundle_timeout
        pending = dict(self._bundles or {})
        reformed: dict[str, float] = {}
        bundle_problems: dict[str, list[str]] = {}
        unreadable: dict[str, str] = {}
        with ExitStack() as stack:
            own_driver, own_session = stack.enter_context(self._connect(self.node))
            readers = self._open_peers(stack, peer_ports, unreadable)
            while True:
                got = {s.port: s.oper_up for s in own_driver.oper_state(own_session, list(want))}
                bad = [p for p in want if got.get(p) != want[p]]
                oper = self._read_peers(readers, peer_ports, unreadable, strict=True)
                followed = {
                    key: oper[key] == want[port]
                    for port, key in self._peer_keys(self.interfaces).items()
                    if key in oper
                }
                for name in list(pending):
                    problems = own_driver.bundle_problems(own_session, {name: pending[name]})
                    if problems:
                        bundle_problems[name] = problems
                    else:
                        reformed[name] = time.monotonic() - t0
                        del pending[name]
                        bundle_problems.pop(name, None)
                now = time.monotonic()
                if bad and now >= deadline:
                    break  # a port still wrong fails now, not at the bundle deadline
                ports_done = (not bad and all(followed.values())) or now >= deadline
                if ports_done and (not pending or now >= bundle_deadline):
                    break
                time.sleep(self._poll)
        if bad:
            raise TimeoutError(
                f"{self.node}: {', '.join(sorted(bad))} not in the expected oper state "
                f"after {self._verify_timeout} s"
            )
        if pending:
            lines = "; ".join(
                f"{name}: {', '.join(bundle_problems.get(name, []))}" for name in sorted(pending)
            )
            raise TimeoutError(
                f"{self.node}: bundle(s) {', '.join(sorted(pending))} did not re-form "
                f"after {self._bundle_timeout} s ({lines})"
            )
        self.peer_followed_up = followed
        detail: dict[str, Any] = {"peer_followed_up": followed, "bundles_reformed": reformed}
        if self._bundles_unknown is not None:
            detail["bundles_unknown"] = self._bundles_unknown
        if unreadable:
            detail["peers_unreadable"] = unreadable
        return ActionRecord(started, time.time_ns(), json.dumps(detail, sort_keys=True))

    def _peer_keys(self, ports: list[str]) -> dict[str, str]:
        """Own port -> the "peer_node:peer_port" key of its far end, for ports in the link table."""
        peers = _peers_of(self._topology, self.node)
        return {p: f"{peers[p][0]}:{peers[p][1]}" for p in ports if p in peers}

    def _peer_ports(self, ports: list[str]) -> dict[str, list[str]]:
        by_node: dict[str, list[str]] = {}
        peers = _peers_of(self._topology, self.node)
        for p in ports:
            if p in peers:
                by_node.setdefault(peers[p][0], []).append(peers[p][1])
        return by_node

    def _open_peers(
        self,
        stack: ExitStack,
        peer_ports: dict[str, list[str]],
        unreadable: dict[str, str],
    ) -> dict[str, tuple[Any, Any]]:
        readers: dict[str, tuple[Any, Any]] = {}
        for peer_node in sorted(peer_ports):
            try:
                readers[peer_node] = stack.enter_context(self._connect(peer_node))
            except Exception as exc:  # noqa: BLE001 - recorded with its reason, not hidden
                unreadable[peer_node] = f"cannot open a session: {exc}"
        return readers

    @staticmethod
    def _read_peers(
        readers: dict[str, tuple[Any, Any]],
        peer_ports: dict[str, list[str]],
        unreadable: dict[str, str],
        *,
        strict: bool,
    ) -> dict[str, bool]:
        """Oper state of each peer port as "node:port" -> up.

        A driver that does not read state (`NotSupportedByDriver`) puts the
        peer in `unreadable` with the reason. Any other error raises when
        `strict`, and is recorded the same way otherwise.
        """
        oper: dict[str, bool] = {}
        for peer_node, ports in peer_ports.items():
            if peer_node not in readers or peer_node in unreadable:
                continue
            driver, session = readers[peer_node]
            try:
                for s in driver.oper_state(session, ports):
                    oper[f"{peer_node}:{s.port}"] = s.oper_up
            except NotSupportedByDriver as exc:
                unreadable[peer_node] = str(exc)
            except Exception as exc:  # noqa: BLE001
                if strict:
                    raise
                unreadable[peer_node] = f"{type(exc).__name__}: {exc}"
        return oper

    def restore_spec(self) -> dict[str, Any]:
        spec: dict[str, Any] = {
            "node": self.node,
            "interfaces": self.interfaces,
            "admin_up": self._admin_up,
            # None until prepare() reads them: "not read", never "none".
            "bundles": self._bundles,
            "topology": self._topology.model_dump(mode="json"),
        }
        if self._bundles_unknown is not None:
            spec["bundles_unknown"] = self._bundles_unknown
        return spec


def validate_switch_target(
    kind: str,
    spec: "ImpairmentSpec",
    topology: "DeployedTopology",
    required: tuple[str, ...] = ("node", "interfaces"),
) -> list[str]:
    """Checks every switch-port impairment shares: no params, a known node, a driver, linked ports.

    `required` names the target keys the kind needs; `node` and `interfaces`
    are always read. Kind-specific keys are for the caller to check.
    """
    from fabricgym._infrastructure.fabric.nos_registry import (
        UnknownNosKind,
        default_nos_registry,
    )

    if spec.params:
        return [f"{kind} takes no params"]
    target = spec.target
    missing = [k for k in required if k not in target]
    if missing:
        return [f"{kind} target needs {', '.join(missing)}"]
    node = next((n for n in topology.nodes if n.name == target["node"]), None)
    if node is None:
        return [f"node '{target['node']}' is not in topology '{topology.name}'"]
    ports = target["interfaces"]
    if not isinstance(ports, list) or not ports or not all(isinstance(p, str) for p in ports):
        return [f"{kind} 'interfaces' must be a list with at least one port name"]
    errors: list[str] = []
    try:
        defn = default_nos_registry().definition_for_kind(node.kind)
    except UnknownNosKind as exc:
        errors.append(f"node '{node.name}': {exc}")
    else:
        if defn.driver is None:
            errors.append(
                f"node '{node.name}' is of kind '{node.kind}', whose NOS plugin "
                f"'{defn.qualified_name}' has no driver to reach its ports"
            )
    linked = _peers_of(topology, node.name)
    errors += [f"'{p}' is not in the link table of '{node.name}'" for p in ports if p not in linked]
    return errors


def _validate(spec: "ImpairmentSpec", topology: "DeployedTopology") -> list[str]:
    return validate_switch_target("switch-link", spec, topology)


def _factory(spec: "ImpairmentSpec", ctx: "ImpairmentContext") -> SwitchLink:
    return SwitchLink(
        ctx.topology,
        spec.target["node"],
        list(spec.target["interfaces"]),
        credentials=ctx.credential_store,
    )


def _from_restore_spec(
    spec: dict[str, Any], creds: "Optional[CredentialStore]" = None
) -> SwitchLink:
    from fabricgym._domain.fabric.deployed import DeployedTopology

    return SwitchLink(
        DeployedTopology.model_validate(spec["topology"]),
        spec["node"],
        spec["interfaces"],
        spec.get("admin_up"),
        credentials=creds,
        bundles=spec.get("bundles"),
        bundles_unknown=spec.get("bundles_unknown"),
    )


switch_link_definition = ImpairmentDefinition(
    vendor="fabricgym",
    name="switch-link",
    description="Shut a switch's ports through its driver, then bring them back up.",
    # A driver call plus the device's admin-state change; one batched operation.
    # Not yet measured on hardware; 2.0 s is the plan's figure.
    actuation_fidelity_s=2.0,
    verify_timeout_s=max(VERIFY_TIMEOUT_S, BUNDLE_VERIFY_TIMEOUT_S),
    validate=_validate,
    adapter_factory=_factory,
    from_restore_spec=_from_restore_spec,
)
