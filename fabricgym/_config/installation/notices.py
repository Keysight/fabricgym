"""``NOTICE`` events (docs/site/contributing/design/installation.md#invariants: a notice precedes any installation work).

The library never prints. ``emit`` logs a structlog event and hands the notice to
each registered sink; the CLI registers a sink that prints ``NOTICE: <message>`` to
standard error, and an embedding program reads the log.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import structlog

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Notice:
    """One thing installation work wants the user told.

    Print it as `NOTICE: <message>`, except kind `version-warning`, whose message is a
    whole line beginning `WARNING:`.

    Since: v1.0.0
    """

    kind: str
    """A stable tag, such as `refresh`, `refresh-deferred` or `install-failed`."""
    message: str
    """The text, without the `NOTICE:` prefix."""


Sink = Callable[[Notice], None]

_sinks: list[Sink] = []


def add_sink(fn: Sink) -> Callable[[], None]:
    """Register `fn` to receive every notice; return a function that unregisters it.

    Every notice is also logged as the structlog event `installation_notice`,
    so a program that only reads its logs needs no sink.

    Args:
        fn: Called with each [Notice][]; an exception it raises is logged and ignored.

    Returns:
        A function that removes `fn` again.

    Since: v1.0.0
    """
    entry: Sink = fn
    _sinks.append(entry)

    def remove() -> None:
        # Identity, not equality: bound methods compare equal across instances.
        for i, registered in enumerate(_sinks):
            if registered is entry:
                del _sinks[i]
                return

    return remove


def emit(notice: Notice) -> None:
    """Log ``notice`` as ``installation_notice`` and pass it to each sink."""
    logger.info("installation_notice", kind=notice.kind, message=notice.message)
    for sink in list(_sinks):
        try:
            sink(notice)
        except Exception:  # a bad sink must not hide the notice from the rest
            logger.exception("installation_notice_sink_failed", kind=notice.kind)
