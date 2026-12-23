"""NOTICE events (docs/site/contributing/design/installation.md#invariants: a notice precedes any installation work)."""

import pytest
from structlog.testing import capture_logs

from fabricgym._config.installation.notices import Notice, add_sink, emit

pytestmark = pytest.mark.unit


def test_notice_reaches_sinks_and_structlog() -> None:
    got: list[Notice] = []
    remove = add_sink(got.append)
    notice = Notice(kind="not-initialized", message="acme plugin not initialized")
    with capture_logs() as logs:
        emit(notice)
    assert got == [notice]
    events = [e for e in logs if e["event"] == "installation_notice"]
    assert events and events[0]["kind"] == "not-initialized"
    assert events[0]["message"] == "acme plugin not initialized"
    remove()


def test_removed_sink_gets_nothing() -> None:
    got: list[Notice] = []
    remove = add_sink(got.append)
    remove()
    remove()  # idempotent
    emit(Notice(kind="k", message="m"))
    assert got == []


def test_raising_sink_does_not_stop_later_sinks() -> None:
    got: list[Notice] = []

    def bad(_n: Notice) -> None:
        raise RuntimeError("sink broke")

    removers = [add_sink(bad), add_sink(got.append)]
    try:
        emit(Notice(kind="k", message="m"))
    finally:
        for remove in removers:
            remove()
    assert [n.message for n in got] == ["m"]
