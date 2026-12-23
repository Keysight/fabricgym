"""clab-link: take a containerlab node's fabric interface down, and back up."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any, Callable, Optional

from fabricgym._domain.impairments.registry import ActionRecord, ImpairmentDefinition
from fabricgym._infrastructure.impairments._clab import docker_runner, endpoint, validate_target

if TYPE_CHECKING:
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.fabric.deployed import DeployedTopology
    from fabricgym._domain.impairments.registry import ImpairmentContext
    from fabricgym._domain.impairments.spec import ImpairmentSpec

IFF_UP = 0x1


# The one verify deadline: the adapter enforces it, the definition declares it.
VERIFY_TIMEOUT_S = 10.0


class ClabLink:
    def __init__(
        self,
        container_id: str,
        interface: str,
        prior_admin_up: Optional[bool] = None,
        *,
        run: Optional[Callable[[str], str]] = None,
        verify_timeout_s: float = VERIFY_TIMEOUT_S,
    ) -> None:
        self.container_id = container_id
        self.interface = interface
        self._run = run or docker_runner(container_id)
        self._prior = prior_admin_up
        self._verify_timeout = verify_timeout_s

    def _admin_up(self) -> bool:
        return bool(int(self._run(f"cat /sys/class/net/{self.interface}/flags"), 16) & IFF_UP)

    def _act(self, cmd: str, what: str) -> ActionRecord:
        start = time.time_ns()
        self._run(cmd)
        return ActionRecord(start, time.time_ns(), what)

    def prepare(self) -> None:
        """Read the interface's admin state, read-only, so restore_spec() is self-sufficient."""
        if self._prior is None:
            self._prior = self._admin_up()

    def inject(self) -> ActionRecord:
        self.prepare()
        return self._act(f"ip link set {self.interface} down", "down")

    def restore(self) -> ActionRecord:
        if self._prior is False:
            return ActionRecord(
                time.time_ns(), time.time_ns(), "left down (was down before inject)"
            )
        return self._act(f"ip link set {self.interface} up", "up")

    def verify(self) -> ActionRecord:
        start = time.time_ns()
        want_up = self._prior is not False
        deadline = time.monotonic() + self._verify_timeout
        while True:
            state = self._run(f"cat /sys/class/net/{self.interface}/operstate")
            if (state == "up") == want_up:
                return ActionRecord(start, time.time_ns(), f"operstate {state}")
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"{self.container_id}:{self.interface} operstate is '{state}' after "
                    f"{self._verify_timeout} s"
                )
            time.sleep(0.05)

    def restore_spec(self) -> dict[str, Any]:
        return {
            "container_id": self.container_id,
            "interface": self.interface,
            "prior_admin_up": self._prior,
        }


def _validate(spec: "ImpairmentSpec", topology: "DeployedTopology") -> list[str]:
    if spec.params:
        return ["clab-link takes no params"]
    return validate_target("clab-link", spec, topology)


def _preflight(spec: "ImpairmentSpec", ctx: "ImpairmentContext") -> list[str]:
    """Read-only: the container runs and has the interface."""
    link = _factory(spec, ctx)
    try:
        link._admin_up()
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        return [f"{link.container_id}: cannot read {link.interface} ({exc})"]
    return []


def _factory(spec: "ImpairmentSpec", ctx: "ImpairmentContext") -> ClabLink:
    return ClabLink(*endpoint(spec, ctx.topology))


def _from_restore_spec(
    spec: dict[str, Any], _creds: "Optional[CredentialStore]" = None
) -> ClabLink:
    return ClabLink(spec["container_id"], spec["interface"], spec.get("prior_admin_up"))


clab_link_definition = ImpairmentDefinition(
    vendor="fabricgym",
    name="clab-link",
    description="Take a containerlab node's fabric interface down, then back up.",
    # measured in tests/clab/test_impairments_clab.py: p95 0.059 s, max 0.061 s
    # over 40 actions (Docker Desktop on macOS) on 2026-10-06; p95 rounded up to
    # 0.10 s plus 0.05 s margin.
    actuation_fidelity_s=0.15,
    verify_timeout_s=VERIFY_TIMEOUT_S,
    validate=_validate,
    adapter_factory=_factory,
    from_restore_spec=_from_restore_spec,
    preflight=_preflight,
)
