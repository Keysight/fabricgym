"""Shared fakes for the iperf3-based runner tests (flow engine, traffic, iperf3).

The runners reach hosts only through ``RankInfo.executor.execute``. These
fakes stand in for that layer: each ``FakeExecutor`` records every
``(command, timeout)`` it is sent and answers from a scripted responder, so a
test can drive a runner's real ``run()`` end to end (real ``create_ranks``,
real ``RankCoordinator``, real ``iperf3_utils``) without touching a host.
"""

import io
import json
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from fabricgym._domain.fabric.deployed import (
    DeployedInterface,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole

Responder = Callable[[str], subprocess.CompletedProcess]


def ok(command: str, stdout: str = "") -> subprocess.CompletedProcess:
    """A successful CompletedProcess for ``command``."""
    return subprocess.CompletedProcess(args=command, returncode=0, stdout=stdout, stderr="")


def client_target(command: str) -> str | None:
    """Return the ``-c`` target IP of an iperf3 client command, else None."""
    argv = command.split()
    if argv[:2] == ["iperf3", "-c"]:
        return argv[2]
    return None


class FakeExecutor:
    """Records each command; answers from ``responder`` (which may raise)."""

    def __init__(self, name: str, responder: Responder | None = None):
        self.name = name
        self.responder = responder or ok
        self.calls: list[tuple[str, int]] = []
        self._lock = threading.Lock()

    def execute(self, command: str, timeout: int = 30) -> subprocess.CompletedProcess:
        with self._lock:
            self.calls.append((command, timeout))
        return self.responder(command)

    @property
    def commands(self) -> list[str]:
        return [c for c, _ in self.calls]


class FakePopen:
    """A scripted ``subprocess.Popen`` for ``execute_interactive``.

    ``poll()`` returns None until ``clock()`` reaches ``started + finish_after_s``
    (``finish_after_s=None`` never finishes), then ``returncode``. ``kill()``
    finishes it with -9.
    """

    def __init__(
        self,
        clock: Callable[[], float],
        *,
        stdout: str = "",
        stderr: str = "",
        returncode: int = 0,
        finish_after_s: float | None = 0.0,
    ):
        self._clock = clock
        self._finish_at = None if finish_after_s is None else clock() + finish_after_s
        self.stdout = io.StringIO(stdout)
        self.stderr = io.StringIO(stderr)
        self.stdin = None
        self._returncode = returncode
        self.returncode: int | None = None
        self.killed = False

    def poll(self) -> int | None:
        if self.returncode is None and self._finish_at is not None:
            if self._clock() >= self._finish_at:
                self.returncode = self._returncode
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode if self.returncode is not None else -9


class FakeInteractiveExecutor(FakeExecutor):
    """A FakeExecutor whose ``execute_interactive`` hands out scripted ``FakePopen``s.

    ``popen_factory(command)`` returns the ``FakePopen`` for a client command, or
    raises to simulate a failed start. Every command is recorded in ``interactive``.
    """

    def __init__(
        self,
        name: str,
        popen_factory: Callable[[str], FakePopen] | None = None,
        responder: Responder | None = None,
    ):
        super().__init__(name, responder)
        self.popen_factory = popen_factory
        self.interactive: list[str] = []
        self.popens: list[FakePopen] = []

    def execute_interactive(self, command: str) -> FakePopen:
        self.interactive.append(command)
        assert self.popen_factory is not None, "no popen_factory scripted"
        proc = self.popen_factory(command)
        self.popens.append(proc)
        return proc


def host_ip(i: int) -> str:
    """Fabric IP of the i-th host built by ``make_topology``."""
    return f"192.0.2.{i + 10}"


def make_topology(
    n_hosts: int,
    *,
    measured_bandwidth_gbps: float | None = 100.0,
    fabric_ips: list[str | None] | None = None,
    leaves: list[str] | None = None,
) -> DeployedTopology:
    """A containerlab-shaped DeployedTopology with ``n_hosts`` docker hosts h0..hN-1.

    ``leaves[i]``, when given, is host i's leaf: its one interface's peer.
    Without it hosts have no interfaces, so no leaf information.
    """
    ips = fabric_ips if fabric_ips is not None else [host_ip(i) for i in range(n_hosts)]

    def interfaces(i: int) -> list[DeployedInterface]:
        if leaves is None:
            return []
        return [DeployedInterface(name="eth1", peer=leaves[i], peer_port=f"e{i}")]

    nodes = [
        DeployedNode(
            name=f"h{i}",
            role=NodeRole.HOST,
            tier=-1,
            group=f"leaf{i}",
            profile="l",
            kind="linux",
            nos_version="1",
            fabric_ip=ips[i],
            control_address=f"198.51.100.{i + 10}",
            interfaces=interfaces(i),
            executor=ExecutorConfig.model_validate({"type": "docker", "container_id": f"h{i}"}),
        )
        for i in range(n_hosts)
    ]
    return DeployedTopology(
        name="unit",
        state=DeploymentState.DEPLOYED,
        platform="containerlab",
        measured_bandwidth_gbps=measured_bandwidth_gbps,
        nodes=nodes,
        links=[],
        platform_stash={},
    )


def wire_executors(monkeypatch: pytest.MonkeyPatch, executors: dict[str, Any]) -> list[Any]:
    """Make ``create_ranks`` hand out ``executors[container_id]`` instead of real ones.

    Returns the list of credential stores each ``create_executor`` call received.
    """
    seen_stores: list[Any] = []

    def _create(config: ExecutorConfig, credential_store: Any = None) -> Any:
        seen_stores.append(credential_store)
        return executors[(config.model_extra or {})["container_id"]]

    monkeypatch.setattr("fabricgym._application.rank_builder.create_executor", _create)
    return seen_stores


class FakeClock:
    """A monotonic clock that only moves when the engine sleeps (in 0.25 s steps)."""

    def __init__(self) -> None:
        self.now = 1.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(seconds, 0.25)


IPERF3_BANNER = "iperf 3.16 (cJSON 1.7.15)\nLinux h0 6.8.0 x86_64\n"


def host_responder(log: list[str], *, banner: str = IPERF3_BANNER) -> Responder:
    """Answers every non-client command: ``iperf3 --version`` with ``banner``, others empty.

    Each command is appended to ``log`` (shared across hosts, to check order).
    """

    def respond(command: str) -> subprocess.CompletedProcess:
        log.append(command)
        if command == "iperf3 --version":
            return ok(command, banner)
        return ok(command)

    return respond


_TCP_FIXTURE = Path(__file__).parent / "fixtures" / "iperf3" / "tcp_timed.json"


def tcp_json(gbps: float) -> str:
    """Real iperf3 3.16 TCP ``-J`` output, its receiver totals rewritten to ``gbps``."""
    doc = json.loads(_TCP_FIXTURE.read_text())
    received = doc["end"]["sum_received"]
    received["bytes"] = round(gbps * 1e9 / 8 * received["seconds"])
    return json.dumps(doc)


PopenScript = Callable[[FakeClock, int, int, str], FakePopen]
"""``(clock, sender index, receiver index, command) -> FakePopen`` for one client."""


@dataclass
class Lab:
    """Faked hosts h0..hN-1 wired under ``create_ranks``, with the traffic runner's clock.

    ``log`` holds every command any host was sent, in order (clients included);
    ``phases`` the (sender, receiver) pairs of each ``run_phase`` call.
    """

    execs: list[FakeInteractiveExecutor]
    log: list[str]
    phases: list[list[tuple[str, str]]]
    clock: FakeClock

    @property
    def clients(self) -> list[str]:
        return [c for ex in self.execs for c in ex.interactive]

    @property
    def silent(self) -> bool:
        """No host was sent anything."""
        return not self.log


def wire_lab(
    monkeypatch: pytest.MonkeyPatch,
    n: int,
    *,
    gbps: Callable[[int, int], float] = lambda _s, _r: 1.0,
    popen: PopenScript | None = None,
    banner: str = IPERF3_BANNER,
) -> Lab:
    """Fake ``n`` hosts whose clients finish after 1 s reporting ``gbps(sender, receiver)``.

    The engine and the runners (traffic, connectivity) share one ``FakeClock``, so nothing
    really sleeps; ``popen`` overrides how a client behaves.
    """
    from fabricgym._infrastructure.workloads import connectivity as connectivity_module
    from fabricgym._infrastructure.workloads import flows as flows_module
    from fabricgym._infrastructure.workloads import traffic as traffic_module

    clock = FakeClock()
    monkeypatch.setattr(
        flows_module, "time", SimpleNamespace(sleep=clock.sleep, time_ns=lambda: 1_700_000_000)
    )
    runner_time = SimpleNamespace(monotonic=clock, sleep=clock.sleep)
    monkeypatch.setattr(traffic_module, "time", runner_time)
    monkeypatch.setattr(connectivity_module, "time", runner_time)
    phases: list[list[tuple[str, str]]] = []

    def recording_run_phase(flows: Any, **kwargs: Any) -> Any:
        phases.append([(f.sender.name, f.receiver.name) for f in flows])
        return flows_module.run_phase(flows, clock=clock, **kwargs)

    monkeypatch.setattr(traffic_module, "run_phase", recording_run_phase)
    monkeypatch.setattr(connectivity_module, "run_phase", recording_run_phase)

    log: list[str] = []
    index_of = {host_ip(i): i for i in range(n)}

    def factory(sender: int) -> Callable[[str], FakePopen]:
        def make(command: str) -> FakePopen:
            log.append(command)
            receiver = index_of[client_target(command) or ""]
            if popen is not None:
                return popen(clock, sender, receiver, command)
            return FakePopen(clock, stdout=tcp_json(gbps(sender, receiver)), finish_after_s=1.0)

        return make

    execs = [
        FakeInteractiveExecutor(f"h{i}", factory(i), host_responder(log, banner=banner))
        for i in range(n)
    ]
    wire_executors(monkeypatch, {f"h{i}": ex for i, ex in enumerate(execs)})
    return Lab(execs, log, phases, clock)
