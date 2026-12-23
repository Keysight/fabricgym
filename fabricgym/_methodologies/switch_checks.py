"""Checks that read switches through their drivers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fabricgym._methodologies.values import Check, Problem


def counter_poll_check(
    *, nodes: Callable[[Any], list[str]], max_port_ms: int, max_watermark_ms: int
) -> Check[Any]:
    """A [Check][fabricgym.methodologies.Check] that refuses a run whose switch counters are polled too coarsely.

    Rate and watermark measurements need fresh counters. `capture` and every
    `verify` open each selected node through
    [node_driver][fabricgym.fabric.node_driver] and read its
    `counter_poll_intervals`; `verify` raises one non-transient
    [Problem][fabricgym.methodologies.Problem] per node whose port counter
    polling is disabled or its interval exceeds `max_port_ms`, or whose queue
    or priority-group watermark interval exceeds `max_watermark_ms` or is
    disabled. A node whose driver does not
    report intervals, or that has no driver session (for example a
    containerlab node configured by `exec`, or a missing credential), is
    also one problem, carrying the error text. `verify` reads again, so a step
    that changes the polling is caught, and a node whose intervals differ from
    those `capture` read is one more problem. The check only reads and
    refuses; it never changes a switch.

    The topology and credentials come from the [Target][fabricgym.methodologies.Target]
    the check receives. A node that cannot be reached over the network aborts
    `capture`, as for any check; in `verify` it is a failed check.

    Args:
        nodes: Selects the node names to read from the target, such as
            `lambda target: target.nodes()`.
        max_port_ms: The longest acceptable port-counter interval, in ms.
        max_watermark_ms: The longest acceptable queue and priority-group
            watermark interval, in ms.

    Returns:
        The check, named `counter-polling`.

    Example:
        ```python {.illustrative}
        from fabricgym.methodologies import counter_poll_check

        check = counter_poll_check(
            nodes=lambda target: target.nodes(), max_port_ms=500, max_watermark_ms=1000
        )
        ```

    Since: v1.0.0
    """

    def read(target: Any) -> dict[str, dict[str, Any]]:
        from contextlib import ExitStack

        from fabricgym._application.fabric_facade import node_driver
        from fabricgym._infrastructure.fabric.nos_adapter import NotSupportedByDriver

        got: dict[str, dict[str, Any]] = {}
        for node in nodes(target):
            with ExitStack() as stack:
                try:
                    driver, session = stack.enter_context(
                        node_driver(target.topology, node, target.credential_store)
                    )
                except ValueError as exc:  # no session to open: a fact about the node
                    got[node] = {"error": str(exc)}
                    continue
                try:
                    found = driver.counter_poll_intervals(session)
                except NotSupportedByDriver as exc:
                    got[node] = {"unsupported": exc.method}
                    continue
            got[node] = {
                "port_ms": found.port_ms,
                "queue_watermark_ms": found.queue_watermark_ms,
                "pg_watermark_ms": found.pg_watermark_ms,
            }
        return got

    def capture(target: Any, params: Any) -> dict[str, dict[str, Any]]:
        return read(target)

    def verify(target: Any, params: Any, reference: Any) -> list[Problem]:
        problems: list[Problem] = []
        for node, got in read(target).items():
            if "unsupported" in got:
                problems.append(
                    Problem(f"{node}: its driver does not support {got['unsupported']}")
                )
                continue
            if "error" in got:
                problems.append(Problem(f"{node}: {got['error']}"))
                continue
            found: list[str] = []
            if got["port_ms"] is None:
                found.append("port polling disabled")
            elif got["port_ms"] > max_port_ms:
                found.append(f"port {got['port_ms']} ms (limit {max_port_ms} ms)")
            for label, key in (
                ("queue watermark", "queue_watermark_ms"),
                ("priority-group watermark", "pg_watermark_ms"),
            ):
                if got[key] is None:
                    found.append(f"{label} disabled")
                elif got[key] > max_watermark_ms:
                    found.append(f"{label} {got[key]} ms (limit {max_watermark_ms} ms)")
            if found:
                problems.append(Problem(f"{node}: counter polling too coarse: {', '.join(found)}"))
            started = (reference or {}).get(node)
            if started is not None and started != got:
                problems.append(
                    Problem(
                        f"{node}: counter polling changed during the run: was {started}, now {got}"
                    )
                )
        return problems

    return Check(name="counter-polling", capture=capture, verify=verify)
