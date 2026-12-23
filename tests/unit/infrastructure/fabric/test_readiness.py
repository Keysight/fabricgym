import pytest

from fabricgym._domain.fabric.desired import DesiredInterface, NodeDesiredState
from fabricgym._infrastructure.fabric.readiness import NodeNotReady, await_node_ready

pytestmark = pytest.mark.unit


def _desired() -> NodeDesiredState:
    return NodeDesiredState(
        node="sw1",
        kind="sonic",
        interfaces=[DesiredInterface(name="Ethernet0")],
    )


class FakeAdapter:
    def __init__(self, ready_after: int) -> None:
        self.calls = 0
        self.ready_after = ready_after

    def discover_interfaces(self, executor) -> list[dict]:
        self.calls += 1
        oper = "up" if self.calls > self.ready_after else "down"
        return [{"name": "Ethernet0", "oper_state": oper, "admin_state": "up"}]

    def counters_present(self, executor, ports) -> bool:
        return self.calls > self.ready_after


def test_returns_elapsed_once_ready() -> None:
    fake_time = {"now": 0.0}

    def clock() -> float:
        return fake_time["now"]

    def sleep(s: float) -> None:
        fake_time["now"] += s

    elapsed = await_node_ready(
        object(),
        FakeAdapter(ready_after=3),
        _desired(),
        timeout_s=900,
        poll_s=10,
        sleep=sleep,
        clock=clock,
    )
    assert elapsed == pytest.approx(30.0)


def test_raises_named_timeout() -> None:
    fake_time = {"now": 0.0}

    def clock() -> float:
        return fake_time["now"]

    def sleep(s: float) -> None:
        fake_time["now"] += s

    with pytest.raises(NodeNotReady, match="Ethernet0"):
        await_node_ready(
            object(),
            FakeAdapter(ready_after=10_000),
            _desired(),
            timeout_s=60,
            poll_s=10,
            sleep=sleep,
            clock=clock,
        )
