"""clab-rate: cap a containerlab node's fabric interface's egress rate, and lift the cap."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, Any, Callable, Optional

from fabricgym._domain.impairments.registry import ActionRecord, ImpairmentDefinition
from fabricgym._infrastructure.impairments._clab import docker_runner as _docker_runner
from fabricgym._infrastructure.impairments._clab import endpoint, validate_target

if TYPE_CHECKING:
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.fabric.deployed import DeployedTopology
    from fabricgym._domain.impairments.registry import ImpairmentContext
    from fabricgym._domain.impairments.spec import ImpairmentSpec

# tc's own rate syntax, bits per second; a typo such as "1G" (bytes in tc) is refused.
_RATE = re.compile(r"^(\d+(?:\.\d+)?)(kbit|mbit|gbit)$")
_UNIT = {"kbit": 1e3, "mbit": 1e6, "gbit": 1e9}
# The token bucket holds 8 ms of traffic, and never less than 256 KiB: a smaller
# bucket than a few GSO super-packets (64 KiB each on a veth) caps below the rate.
BURST_S = 0.008
BURST_FLOOR_BYTES = 262_144
LATENCY = "50ms"
VERIFY_TIMEOUT_S = 10.0


def _bits_per_s(rate: str) -> float:
    m = _RATE.match(rate)
    if m is None:
        raise ValueError(rate)
    return float(m.group(1)) * _UNIT[m.group(2)]


def burst_bytes(rate: str) -> int:
    return max(round(_bits_per_s(rate) / 8 * BURST_S), BURST_FLOOR_BYTES)


def _handle(root_line: str) -> str:
    """The root qdisc's handle in `tc qdisc show dev X root`: `0:` is the kernel default."""
    parts = root_line.split()
    return parts[2] if len(parts) > 2 else ""


class ClabRate:
    def __init__(
        self,
        container_id: str,
        interface: str,
        rate: str,
        *,
        run: Optional[Callable[[str], str]] = None,
        verify_timeout_s: float = VERIFY_TIMEOUT_S,
    ) -> None:
        self.container_id = container_id
        self.interface = interface
        self.rate = rate
        self._run = run or _docker_runner(container_id)
        self._verify_timeout = verify_timeout_s

    def _root(self) -> str:
        return self._run(f"tc qdisc show dev {self.interface} root")

    def _where(self) -> str:
        return f"{self.container_id}:{self.interface}"

    def prepare(self) -> None:
        """Nothing to remember: inject only ever replaces the kernel default."""

    def inject(self) -> ActionRecord:
        start = time.time_ns()
        root = self._root()
        if _handle(root) != "0:":
            raise RuntimeError(
                f"{self._where()} already has a root qdisc ({root}); clab-rate replaces only "
                "the kernel default, since another qdisc could not be put back"
            )
        shape = f"tbf rate {self.rate} burst {burst_bytes(self.rate)} latency {LATENCY}"
        self._run(f"tc qdisc replace dev {self.interface} root {shape}")
        return ActionRecord(start, time.time_ns(), shape)

    def restore(self) -> ActionRecord:
        start = time.time_ns()
        root = self._root()
        if _handle(root) == "0:":
            return ActionRecord(start, time.time_ns(), "already uncapped")
        if not root.startswith("qdisc tbf "):
            raise RuntimeError(
                f"{self._where()} root qdisc is not clab-rate's tbf ({root}); left in place"
            )
        self._run(f"tc qdisc del dev {self.interface} root")
        return ActionRecord(start, time.time_ns(), "uncapped")

    def verify(self) -> ActionRecord:
        start = time.time_ns()
        deadline = time.monotonic() + self._verify_timeout
        while True:
            root = self._root()
            if _handle(root) == "0:":
                return ActionRecord(start, time.time_ns(), "default qdisc")
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"{self._where()} root qdisc is still '{root}' after {self._verify_timeout} s"
                )
            time.sleep(0.05)

    def restore_spec(self) -> dict[str, Any]:
        return {"container_id": self.container_id, "interface": self.interface, "rate": self.rate}


def _validate(spec: "ImpairmentSpec", topology: "DeployedTopology") -> list[str]:
    params = dict(spec.params)
    errors: list[str] = []
    rate = params.pop("rate", None)
    if rate is None:
        errors.append("clab-rate needs params.rate, such as '1gbit'")
    elif not isinstance(rate, str) or _RATE.match(rate) is None or _bits_per_s(rate) <= 0:
        errors.append(
            f"clab-rate rate '{rate}' is not a positive rate in kbit, mbit or gbit, such as '1gbit'"
        )
    if params:
        errors.append(f"clab-rate unknown params: {', '.join(sorted(params))}")
    return errors + validate_target("clab-rate", spec, topology)


def _preflight(spec: "ImpairmentSpec", ctx: "ImpairmentContext") -> list[str]:
    """Read-only: the container runs, has the interface, and its root qdisc is the default."""
    cap = _factory(spec, ctx)
    try:
        root = cap._root()
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        return [f"{cap._where()}: cannot read the root qdisc ({exc})"]
    if _handle(root) != "0:":
        return [
            f"{cap._where()} already has a root qdisc ({root}); remove it "
            f"(tc qdisc del dev {cap.interface} root) or leave this interface uncapped"
        ]
    return []


def _factory(spec: "ImpairmentSpec", ctx: "ImpairmentContext") -> ClabRate:
    return ClabRate(*endpoint(spec, ctx.topology), spec.params["rate"])


def _from_restore_spec(
    spec: dict[str, Any], _creds: "Optional[CredentialStore]" = None
) -> ClabRate:
    return ClabRate(spec["container_id"], spec["interface"], spec["rate"])


clab_rate_definition = ImpairmentDefinition(
    vendor="fabricgym",
    name="clab-rate",
    description="Cap a containerlab node's fabric interface's egress rate, then lift the cap.",
    # measured on 2026-11-14 (Docker Desktop on macOS), 40 actions of two docker
    # execs each (read the root qdisc, then change it): p95 0.129 s, max 0.130 s;
    # p95 rounded up to 0.15 s plus 0.05 s margin. Re-measured by
    # tests/clab/test_impairments_clab.py::test_measure_clab_rate_actuation_fidelity.
    actuation_fidelity_s=0.20,
    verify_timeout_s=VERIFY_TIMEOUT_S,
    validate=_validate,
    adapter_factory=_factory,
    from_restore_spec=_from_restore_spec,
    preflight=_preflight,
)
