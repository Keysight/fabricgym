"""Result types for iperf3 flows: plain frozen dataclasses, no I/O."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Interval:
    """One reporting interval of a flow: how long it lasted and the bytes it carried.

    The duration matters. iperf3 reports intervals from its send loop, so a
    blocked sender yields one interval covering the whole stall, not a run of
    empty 0.1 s ones.
    """

    seconds: float
    nbytes: int

    @property
    def rate(self) -> float:
        return self.nbytes / self.seconds if self.seconds > 0 else 0.0


@dataclass(frozen=True)
class FlowResult:
    """What one iperf3 flow measured, from the receiver's side where iperf3 offers it.

    ``delivered_bytes`` and ``seconds`` come from the receiver; ``sent_bytes``
    from the sender. ``retransmits`` is TCP only; ``lost_packets`` and
    ``packets`` are UDP only.
    """

    sender: str
    receiver: str
    delivered_bytes: int
    seconds: float
    retransmits: int | None
    lost_packets: int | None
    packets: int | None
    intervals: list[Interval]
    sent_bytes: int | None = None
    status: str = "ok"

    @property
    def gbps(self) -> float:
        if self.seconds <= 0:
            return 0.0
        return self.delivered_bytes * 8 / self.seconds / 1e9


@dataclass(frozen=True)
class PhaseResult:
    """Flows that ran concurrently, with the wall time from first start to last finish.

    ``inject_ns`` is the wall-clock time (ns since the epoch) at which the
    phase's ``inject`` callback fired; ``injected_in_flight`` says whether any
    flow was still running then. Both are None when nothing was injected.
    """

    seconds: float
    flows: list[FlowResult]
    inject_ns: int | None = None
    injected_in_flight: bool | None = None
