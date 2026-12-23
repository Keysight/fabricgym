"""Outcome-based post-reload readiness gate (docs/site/contributing/design/desired-state-deploy.md#readiness-gate).

No hard-coded recovery duration: poll until owned interfaces are oper-up and
the driver reports counter entries for owned ports (presence, NOT advancement —
counters don't tick without traffic). The returned elapsed time turns per-site
recovery folklore into measured data."""

from __future__ import annotations

import time
from typing import Any, Callable

import structlog

from fabricgym._domain.fabric.desired import NodeDesiredState

logger = structlog.get_logger(__name__)


class NodeNotReady(TimeoutError):
    pass


def await_node_ready(
    executor: Any,
    adapter: Any,
    desired: NodeDesiredState,
    *,
    timeout_s: float = 900.0,
    poll_s: float = 10.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> float:
    want_up = [i.name for i in desired.interfaces if i.admin_up]
    ports = [i.name for i in desired.interfaces]
    start = clock()
    last_reason = "never polled"
    while True:  # probe first, sleep after — a fast recovery returns immediately
        ready = False
        try:
            oper = {e["name"]: e.get("oper_state") for e in adapter.discover_interfaces(executor)}
            down = [n for n in want_up if oper.get(n) != "up"]
            if down:
                last_reason = f"interfaces not oper-up: {down}"
            elif not adapter.counters_present(executor, ports):
                last_reason = "counter entries missing for owned ports"
            else:
                ready = True
        except Exception as exc:  # SSH may bounce mid-reload; keep polling
            last_reason = f"probe error: {exc}"
        if ready:
            elapsed = clock() - start
            logger.info("node_ready", node=desired.node, elapsed_s=round(elapsed, 1))
            return elapsed
        if clock() - start >= timeout_s:
            raise NodeNotReady(f"{desired.node} not ready after {timeout_s}s: {last_reason}")
        sleep(poll_s)
