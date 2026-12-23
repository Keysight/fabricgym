"""iperf3 flow engine: concurrent clients, one server per flow, any failed flow fails the phase.

A phase is a set of flows that run at the same time. The engine starts one
``iperf3 -s`` per flow on its receiver (distinct ports), launches every client
through the sender's executor, polls them to completion, and parses each
client's ``-J`` output. A flow that cannot connect, exits non-zero, prints an
iperf3 error, prints something unparseable, or outlives the phase timeout
raises ``FlowError`` naming the sender and receiver (a timeout names every
unfinished pair); no partial result is returned.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import structlog

from fabricgym._application.exceptions import WorkloadError
from fabricgym._domain.workloads.flows import FlowResult, Interval, PhaseResult
from fabricgym._infrastructure.workloads.coordinator import RankCoordinator, RankInfo
from fabricgym._infrastructure.workloads.executor import ExecutionError
from fabricgym._infrastructure.workloads.iperf3_utils import stop_iperf3_processes

logger = structlog.get_logger(__name__)

_UNREACHABLE_MARKERS = (
    "unable to connect",
    "connection refused",
    "no route to host",
    "connection timed out",
)
SERVER_SETTLE_S = 1.0
_POLL_INTERVAL_S = 0.05
_BYTES_PHASE_TIMEOUT_S = 300.0
_TIMED_PHASE_SLACK_S = 30.0
_TIMED_PHASE_FACTOR = 2.0  # a timed phase may take twice its longest duration, plus the slack
_TIMED_INTERVAL_S = 0.0  # see FlowSpec.interval: interval reports make iperf3 overrun -t
_SIZED_INTERVAL_S = 0.1


class FlowError(WorkloadError):
    """A flow failed; ``unreachable`` is True when iperf3 could not connect."""

    def __init__(self, message: str, *, unreachable: bool = False) -> None:
        super().__init__(message)
        self.unreachable = unreachable


def _is_unreachable(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _UNREACHABLE_MARKERS)


@dataclass(frozen=True)
class FlowSpec:
    """One iperf3 flow: sender to receiver on ``port``, for a time or a byte count.

    ``udp_rate_gbps`` is this flow's total rate; the client is given
    ``rate / streams`` per stream. ``connect_timeout_ms``, when set, is passed
    as iperf3's ``--connect-timeout``, so a receiver that never answers ends the
    flow as iperf3's "unable to connect" error instead of waiting out the
    kernel's SYN retries.

    ``interval_s`` is iperf3's report interval (``-i``); unset, it is 0 (no
    interval reports) for a timed flow and 0.1 s for a byte-count flow (see
    ``interval``).
    """

    sender: RankInfo
    receiver: RankInfo
    port: int
    duration_s: int | None = None
    nbytes: int | None = None
    streams: int = 1
    udp_rate_gbps: float | None = None
    interval_s: float | None = None
    connect_timeout_ms: int | None = None

    def __post_init__(self) -> None:
        if (self.duration_s is None) == (self.nbytes is None):
            raise ValueError("a flow takes exactly one of duration_s or nbytes")

    @property
    def pair(self) -> str:
        return f"{self.sender.name} -> {self.receiver.name}"

    def interval(self) -> float:
        """The report interval passed as ``-i``.

        A timed flow takes no interval reports (``-i 0``): iperf3 (3.16
        through 3.22.1) runs its interval reports and its test-end timer on
        the main thread, and each report reads ``TCP_INFO`` from every stream,
        which on a fast host waits on the busy senders. With ``-i 1`` a 3 s
        test ran up to 14 s; with ``-i 0.1`` the reports fell so far behind
        that the test-end timer never came due. A timed flow's result is one
        interval covering the whole test. A byte-count flow ends from its byte
        count, so it keeps 100 ms samples (link-failure's stall analysis reads
        them).
        """
        if self.interval_s is not None:
            return self.interval_s
        return _TIMED_INTERVAL_S if self.duration_s is not None else _SIZED_INTERVAL_S

    def server_command(self) -> str:
        return f"iperf3 -s -B {self.receiver.ip} -p {self.port} -D"

    def client_command(self) -> str:
        parts = [f"iperf3 -c {self.receiver.ip} -p {self.port}"]
        if self.connect_timeout_ms is not None:
            parts.append(f"--connect-timeout {self.connect_timeout_ms}")
        parts.append(
            f"-t {self.duration_s}" if self.duration_s is not None else f"-n {self.nbytes}"
        )
        parts.append(f"-P {self.streams}")
        if self.udp_rate_gbps is not None:
            parts.append(f"-u -b {self.udp_rate_gbps / self.streams:g}G")
        parts.append(f"-i {self.interval():g} -J")
        return " ".join(parts)


def parse_iperf3_json(text: str, *, sender: str, receiver: str) -> FlowResult:
    """Turn one client's ``iperf3 -J`` output into a ``FlowResult``.

    Delivered bytes and duration come from the receiver's totals
    (``end.sum_received``); retransmits from the sender's. UDP loss comes from
    the server-reported block. Raises ``FlowError`` naming the pair when the
    output is not JSON, carries an iperf3 ``error``, or lacks the totals.
    """
    pair = f"{sender} -> {receiver}"
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise FlowError(
            f"iperf3 flow {pair} produced no JSON: {text.strip()[:200]!r}",
            unreachable=_is_unreachable(text),
        ) from exc
    if not isinstance(doc, dict):
        raise FlowError(f"iperf3 flow {pair} produced unexpected JSON: {text.strip()[:200]!r}")
    if doc.get("error"):
        error = str(doc["error"])
        raise FlowError(f"iperf3 flow {pair} failed: {error}", unreachable=_is_unreachable(error))
    try:
        return _result_from_doc(doc, sender, receiver)
    except (KeyError, TypeError, ValueError) as exc:
        raise FlowError(f"iperf3 flow {pair} output lacks expected field {exc}") from exc


def _result_from_doc(doc: dict[str, Any], sender: str, receiver: str) -> FlowResult:
    end = doc["end"]
    sent = end["sum_sent"]
    intervals = [
        Interval(float(i["sum"]["seconds"]), int(i["sum"]["bytes"])) for i in doc["intervals"]
    ]
    if "lost_packets" not in sent:  # TCP: sum_sent carries retransmits, never loss
        received = end["sum_received"]
        return FlowResult(
            sender=sender,
            receiver=receiver,
            delivered_bytes=int(received["bytes"]),
            seconds=float(received["seconds"]),
            retransmits=int(sent["retransmits"]) if "retransmits" in sent else None,
            lost_packets=None,
            packets=None,
            intervals=intervals,
            sent_bytes=int(sent["bytes"]),
        )
    received = end.get("sum_received")
    server = received if received is not None else end["sum"]
    packets = int(server["packets"])
    lost = int(server["lost_packets"])
    if received is not None:
        delivered = int(received["bytes"])
    else:
        delivered = round(int(sent["bytes"]) * (packets - lost) / packets) if packets else 0
    return FlowResult(
        sender=sender,
        receiver=receiver,
        delivered_bytes=delivered,
        seconds=float(server["seconds"]),
        retransmits=None,
        lost_packets=lost,
        packets=packets,
        intervals=intervals,
        sent_bytes=int(sent["bytes"]),
    )


def _unique_ranks(ranks: Iterable[RankInfo]) -> list[RankInfo]:
    return list({rank.name: rank for rank in ranks}.values())


def start_servers(flows: Sequence[FlowSpec]) -> None:
    """Start one daemonised ``iperf3 -s`` per flow, on the flow's receiver and port.

    Raises:
        FlowError: If a receiver cannot start its server.
    """
    for spec in flows:
        try:
            spec.receiver.executor.execute(spec.server_command(), timeout=10)
        except ExecutionError as exc:
            raise FlowError(
                f"could not start iperf3 server on {spec.receiver.name} "
                f"port {spec.port} for {spec.pair}: {exc}"
            ) from exc


def stop_iperf3(ranks: Iterable[RankInfo]) -> None:
    """Kill every iperf3 process on each distinct host in ``ranks``; best-effort."""
    stop_iperf3_processes(RankCoordinator(_unique_ranks(ranks)))


_STOP_CLIENTS = "pkill -9 -f '[i]perf3 -c' || true"  # [i]: do not match this shell itself


def _stop_clients(ranks: Iterable[RankInfo]) -> None:
    """Kill iperf3 clients (not servers) on each distinct host in ``ranks``; best-effort."""
    for rank in _unique_ranks(ranks):
        try:
            rank.executor.execute(_STOP_CLIENTS, timeout=10)
        except Exception as exc:
            logger.warning("client_stop_failed", rank_id=rank.rank_id, error=str(exc))


class _Client:
    """A running iperf3 client: its process and the threads draining its pipes."""

    def __init__(self, spec: FlowSpec, proc: subprocess.Popen[str], started_at: float) -> None:
        self.spec = spec
        self.proc = proc
        self.started_at = started_at
        self.finished_at = 0.0
        self._out: list[str] = []
        self._err: list[str] = []
        # Drain continuously: a long -J run prints more than a pipe buffer holds.
        self._threads = [
            threading.Thread(target=self._drain, args=(proc.stdout, self._out), daemon=True),
            threading.Thread(target=self._drain, args=(proc.stderr, self._err), daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    @staticmethod
    def _drain(stream: Any, sink: list[str]) -> None:
        if stream is not None:
            sink.append(stream.read())

    def result(self) -> FlowResult:
        for thread in self._threads:
            thread.join(timeout=5)
        stdout, stderr = "".join(self._out), "".join(self._err)
        sender, receiver = self.spec.sender.name, self.spec.receiver.name
        if self.proc.returncode != 0:
            if _has_error_json(stdout):
                parse_iperf3_json(
                    stdout, sender=sender, receiver=receiver
                )  # raises with iperf3's text
            detail = (stderr or stdout).strip()[:200]
            raise FlowError(
                f"iperf3 flow {self.spec.pair} exited with status {self.proc.returncode}: {detail}",
                unreachable=_is_unreachable(stderr + stdout),
            )
        return parse_iperf3_json(stdout, sender=sender, receiver=receiver)

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                logger.warning("iperf3_client_wait_timeout", flow=self.spec.pair)


def _has_error_json(text: str) -> bool:
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        return False
    return isinstance(doc, dict) and bool(doc.get("error"))


def _default_timeout(flows: Sequence[FlowSpec]) -> float:
    timed = [f.duration_s for f in flows if f.duration_s is not None]
    sized = any(f.nbytes is not None for f in flows)
    limit = max(timed) * _TIMED_PHASE_FACTOR + _TIMED_PHASE_SLACK_S if timed else 0.0
    return max(limit, _BYTES_PHASE_TIMEOUT_S) if sized else limit


def run_phase(
    flows: Sequence[FlowSpec],
    *,
    manage_servers: bool = True,
    inject: Callable[[], None] | None = None,
    inject_after_s: float = 0.0,
    timeout_s: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> PhaseResult:
    """Run ``flows`` concurrently and return what they measured.

    Starts a server per flow (unless ``manage_servers`` is False, for servers
    the caller already runs), waits a second for them to listen, launches every
    client, and polls until all finish. ``inject``, if given, is called once
    ``inject_after_s`` after the clients start while the phase is still running;
    it is not called if every flow finished earlier. ``timeout_s`` bounds the
    whole phase (default: twice the longest timed duration + 30 s; 300 s for byte-count
    flows).

    The first flow to fail (connection, non-zero exit, iperf3 error, bad
    output) aborts the phase and every local client is killed.

    Who owns servers: with ``manage_servers=True`` the phase starts them and,
    on exit, stops all iperf3 on every sender and receiver. With
    ``manage_servers=False`` the caller owns them; the phase only kills iperf3
    *client* processes on the senders and never touches a server, so a host that
    both sends and receives keeps its servers for later phases.

    Raises:
        FlowError: A flow failed, a server did not start, or the phase timed out.
    """
    if not flows:
        raise FlowError("no flows to run")
    timeout = timeout_s if timeout_s is not None else _default_timeout(flows)
    clients: list[_Client] = []
    try:
        if manage_servers:
            start_servers(flows)
            time.sleep(SERVER_SETTLE_S)
        for spec in flows:
            try:
                proc = spec.sender.executor.execute_interactive(spec.client_command())
            except ExecutionError as exc:
                raise FlowError(f"could not start iperf3 client for {spec.pair}: {exc}") from exc
            clients.append(_Client(spec, proc, clock()))
        results, inject_ns, in_flight = _poll(clients, inject, inject_after_s, timeout, clock)
    finally:
        for client in clients:
            client.kill()
        if manage_servers:
            stop_iperf3([f.sender for f in flows] + [f.receiver for f in flows])
        else:
            _stop_clients([f.sender for f in flows])
    seconds = max(c.finished_at for c in clients) - min(c.started_at for c in clients)
    return PhaseResult(
        seconds=seconds, flows=results, inject_ns=inject_ns, injected_in_flight=in_flight
    )


def _poll(
    clients: list[_Client],
    inject: Callable[[], None] | None,
    inject_after_s: float,
    timeout: float,
    clock: Callable[[], float],
) -> tuple[list[FlowResult], int | None, bool | None]:
    phase_start = clock()
    results: dict[int, FlowResult] = {}
    inject_ns: int | None = None
    in_flight: bool | None = None
    pending_inject = inject
    while len(results) < len(clients):
        now = clock()
        if pending_inject is not None and now - phase_start >= inject_after_s:
            in_flight = any(c.proc.poll() is None for c in clients)
            inject_ns = time.time_ns()
            callback, pending_inject = pending_inject, None
            callback()
        for index, client in enumerate(clients):
            if index not in results and client.proc.poll() is not None:
                client.finished_at = clock()
                results[index] = client.result()
        if len(results) == len(clients):
            break
        if clock() - phase_start > timeout:
            unfinished = ", ".join(c.spec.pair for i, c in enumerate(clients) if i not in results)
            raise FlowError(f"iperf3 phase timed out after {timeout:g} s; unfinished: {unfinished}")
        time.sleep(_POLL_INTERVAL_S)
    return [results[i] for i in range(len(clients))], inject_ns, in_flight
