"""switch-ecn-mark-all: make a switch queue mark every ECN-capable packet, then restore it."""

from __future__ import annotations

import time
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any, Callable, Optional

from fabricgym._domain.impairments.registry import (
    ActionRecord,
    ImpairmentDefinition,
    TargetResult,
)
from fabricgym._infrastructure.impairments.switch_link import _slim, validate_switch_target

if TYPE_CHECKING:
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.fabric.deployed import DeployedTopology
    from fabricgym._domain.impairments.registry import ImpairmentContext
    from fabricgym._domain.impairments.spec import ImpairmentSpec

Connect = Callable[[str], "AbstractContextManager[tuple[Any, Any]]"]

KIND = "switch-ecn-mark-all"


class SwitchEcnMarkAll:
    """Repoint a node's queue at mark-everything through its driver; put the prior marking back."""

    def __init__(
        self,
        topology: "DeployedTopology",
        node: str,
        interfaces: list[str],
        queue: int,
        prior: Optional[dict[str, Any]] = None,
        *,
        credentials: "Optional[CredentialStore]" = None,
        connect: Optional[Connect] = None,
    ) -> None:
        self._topology = _slim(topology, node)
        self.node = node
        self.interfaces = list(interfaces)
        self.queue = queue
        # Each port's marking before inject; None means not read yet. A port
        # whose queue had no marking is present with the value None.
        self._prior = None if prior is None else dict(prior)
        self._credentials = credentials
        self._connect = connect or self._default_connect

    def _default_connect(self, node: str) -> "AbstractContextManager[tuple[Any, Any]]":
        from fabricgym._application.fabric_facade import node_driver
        from fabricgym._domain.fabric.credentials import CredentialStore

        return node_driver(self._topology, node, self._credentials or CredentialStore({}))

    def _read(self) -> dict[str, Any]:
        with self._connect(self.node) as (driver, session):
            found = driver.ecn_marking(session, self.interfaces, self.queue)
        missing = [p for p in self.interfaces if p not in found]
        if missing:
            raise RuntimeError(f"{self.node}: driver returned no marking for {', '.join(missing)}")
        return {p: found[p] for p in self.interfaces}

    def prepare(self) -> None:
        """Read each port's marking, read-only, so restore_spec() is self-sufficient."""
        if self._prior is None:
            self._prior = self._read()

    def inject(self) -> ActionRecord:
        self.prepare()
        started = time.time_ns()
        with self._connect(self.node) as (driver, session):
            driver.set_ecn_mark_all(session, self.interfaces, self.queue)
        completed = time.time_ns()
        per_target = {
            p: TargetResult(started, completed, True, "mark-all") for p in self.interfaces
        }
        return ActionRecord(started, completed, "mark-all", per_target)

    def restore(self) -> ActionRecord:
        """Put every port's queue back, including ports a failed inject left half-changed."""
        if self._prior is None:
            raise RuntimeError(f"{self.node}: the prior ECN marking was never read")
        started = time.time_ns()
        with self._connect(self.node) as (driver, session):
            driver.restore_ecn_marking(session, self.interfaces, self.queue, self._prior)
        return ActionRecord(started, time.time_ns(), "restored")

    def verify(self) -> ActionRecord:
        """Re-read the marking; every port must match what it was before inject."""
        if self._prior is None:
            raise RuntimeError(f"{self.node}: the prior ECN marking was never read")
        started = time.time_ns()
        now = self._read()
        differ = [p for p in self.interfaces if now[p] != self._prior[p]]
        if differ:
            raise RuntimeError(
                f"{self.node}: queue {self.queue} ECN marking differs from before inject on "
                f"{', '.join(differ)}"
            )
        return ActionRecord(started, time.time_ns(), "marking matches prior")

    def restore_spec(self) -> dict[str, Any]:
        return {
            "node": self.node,
            "interfaces": self.interfaces,
            "queue": self.queue,
            "prior": self._prior,
            "topology": self._topology.model_dump(mode="json"),
        }


def _validate(spec: "ImpairmentSpec", topology: "DeployedTopology") -> list[str]:
    queue = spec.target.get("queue")
    if "queue" in spec.target:
        if isinstance(queue, bool) or not isinstance(queue, int) or queue < 0:
            return [f"{KIND} 'queue' must be an integer, 0 or more"]
    return validate_switch_target(KIND, spec, topology, ("node", "interfaces", "queue"))


def _factory(spec: "ImpairmentSpec", ctx: "ImpairmentContext") -> SwitchEcnMarkAll:
    return SwitchEcnMarkAll(
        ctx.topology,
        spec.target["node"],
        list(spec.target["interfaces"]),
        spec.target["queue"],
        credentials=ctx.credential_store,
    )


def _from_restore_spec(
    spec: dict[str, Any], creds: "Optional[CredentialStore]" = None
) -> SwitchEcnMarkAll:
    from fabricgym._domain.fabric.deployed import DeployedTopology

    return SwitchEcnMarkAll(
        DeployedTopology.model_validate(spec["topology"]),
        spec["node"],
        spec["interfaces"],
        spec["queue"],
        spec["prior"],
        credentials=creds,
    )


switch_ecn_mark_all_definition = ImpairmentDefinition(
    vendor="fabricgym",
    name=KIND,
    description=(
        "Make a switch queue mark every ECN-capable packet for one trial; while injected, "
        "packets on the queue that are not ECN-capable are dropped."
    ),
    # One driver call that repoints the queues, a few CONFIG_DB writes; like switch-link,
    # not measured on hardware, so the same 2.0 s.
    actuation_fidelity_s=2.0,
    # Verify is a single read-back with no wait, so it only needs one device round trip; 15 s
    # leaves room for a slow session. Not measured on hardware.
    verify_timeout_s=15.0,
    validate=_validate,
    adapter_factory=_factory,
    from_restore_spec=_from_restore_spec,
)
