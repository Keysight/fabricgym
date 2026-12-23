"""switch-ecn-mark-all: make a switch queue mark every packet for one trial, then restore it."""

from __future__ import annotations

import json
from contextlib import contextmanager
from importlib.metadata import entry_points
from typing import Any, Iterator, Mapping

import pytest

from fabricgym._domain.fabric.deployed import (
    DeployedLink,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.impairments.spec import ImpairmentSpec
from fabricgym._infrastructure.impairments.switch_ecn import (
    SwitchEcnMarkAll,
    switch_ecn_mark_all_definition,
)

pytestmark = pytest.mark.unit

PORTS = ["Ethernet0", "Ethernet4"]
PRIOR: dict[str, Any] = {
    "Ethernet0": {"profile": "wred_a", "min": 1},
    "Ethernet4": None,
}
MARK_ALL: dict[str, Any] = {"profile": "mark_all"}


class FakeDriver:
    def __init__(self) -> None:
        self.marking: dict[str, Any] = dict(PRIOR)
        self.calls: list[tuple[str, Any]] = []
        self.fail_after_first = False

    def ecn_marking(self, session: Any, ports: list[str], queue: int) -> dict[str, Any]:
        self.calls.append(("read", (list(ports), queue)))
        return {p: self.marking[p] for p in ports}

    def set_ecn_mark_all(self, session: Any, ports: list[str], queue: int) -> None:
        self.calls.append(("set", (list(ports), queue)))
        for i, p in enumerate(ports):
            self.marking[p] = MARK_ALL
            if self.fail_after_first and i == 0:
                raise RuntimeError("device went away")

    def restore_ecn_marking(
        self, session: Any, ports: list[str], queue: int, prior: Mapping[str, Any]
    ) -> None:
        self.calls.append(("restore", (list(ports), queue, dict(prior))))
        for p in ports:
            self.marking[p] = prior[p]


class Session:
    def __init__(self, node: str) -> None:
        self.node = node


def _topology() -> DeployedTopology:
    def node(name: str) -> DeployedNode:
        return DeployedNode(
            name=name,
            role=NodeRole.LEAF,
            tier=0,
            profile="p",
            kind="sonic",
            nos_version="",
            control_address="192.0.2.1",
            interfaces=[],
            executor=ExecutorConfig.model_validate({"type": "ssh", "credential_ref": "c"}),
        )

    return DeployedTopology(
        name="t",
        state=DeploymentState.DEPLOYED,
        platform="physical",
        nodes=[node("leaf1"), node("spine1")],
        links=[
            DeployedLink(
                src_node="leaf1", src_port="Ethernet0", dst_node="spine1", dst_port="Ethernet8"
            ),
            DeployedLink(
                src_node="leaf1", src_port="Ethernet4", dst_node="spine1", dst_port="Ethernet12"
            ),
        ],
    )


def _connect_for(driver: FakeDriver) -> Any:
    @contextmanager
    def connect(node: str) -> Iterator[tuple[Any, Any]]:
        yield driver, Session(node)

    return connect


def _setup(prior: Any = None) -> tuple[FakeDriver, SwitchEcnMarkAll]:
    driver = FakeDriver()
    adapter = SwitchEcnMarkAll(_topology(), "leaf1", PORTS, 3, prior, connect=_connect_for(driver))
    return driver, adapter


def test_inject_reads_prior_then_sets() -> None:
    driver, adapter = _setup()
    record = adapter.inject()
    assert [c[0] for c in driver.calls] == ["read", "set"]
    assert driver.calls[1] == ("set", (PORTS, 3))
    assert set(record.per_target) == set(PORTS)
    assert adapter.restore_spec()["prior"] == PRIOR


def test_restore_puts_prior_back() -> None:
    driver, adapter = _setup()
    adapter.inject()
    adapter.restore()
    assert driver.calls[-1] == ("restore", (PORTS, 3, PRIOR))
    assert driver.marking == PRIOR
    adapter.verify()


def test_verify_fails_naming_port_when_not_restored() -> None:
    driver, adapter = _setup()
    adapter.inject()
    adapter.restore()
    driver.marking["Ethernet4"] = MARK_ALL
    with pytest.raises(RuntimeError, match="Ethernet4") as exc:
        adapter.verify()
    assert "Ethernet0" not in str(exc.value)


def test_restore_spec_recovers() -> None:
    driver, adapter = _setup()
    adapter.inject()
    spec = json.loads(json.dumps(adapter.restore_spec()))
    driver.calls.clear()
    rebuilt = switch_ecn_mark_all_definition.from_restore_spec(spec, None)
    assert isinstance(rebuilt, SwitchEcnMarkAll)
    rebuilt._connect = _connect_for(driver)
    rebuilt.restore()
    assert driver.calls == [("restore", (PORTS, 3, PRIOR))]
    assert driver.marking == PRIOR
    assert rebuilt.restore_spec() == spec


def test_partial_set_failure_still_restores() -> None:
    driver, adapter = _setup()
    driver.fail_after_first = True
    with pytest.raises(RuntimeError, match="device went away"):
        adapter.inject()
    assert driver.marking["Ethernet0"] == MARK_ALL
    adapter.restore()
    assert driver.calls[-1] == ("restore", (PORTS, 3, PRIOR))
    assert driver.marking == PRIOR


def _spec(target: dict[str, Any], params: dict[str, Any] | None = None) -> ImpairmentSpec:
    return ImpairmentSpec(name="x", kind="switch-ecn-mark-all", target=target, params=params or {})


def test_validate_errors() -> None:
    v = switch_ecn_mark_all_definition.validate
    topo = _topology()
    good = {"node": "leaf1", "interfaces": PORTS, "queue": 3}
    assert v(_spec(good), topo) == []
    no_queue = {"node": "leaf1", "interfaces": PORTS}
    assert v(_spec(no_queue), topo) == ["switch-ecn-mark-all target needs queue"]
    for bad in (-1, True, "3", 1.5):
        errs = v(_spec({**good, "queue": bad}), topo)
        assert len(errs) == 1 and "queue" in errs[0]
    errs = v(_spec(good, {"a": 1}), topo)
    assert errs == ["switch-ecn-mark-all takes no params"]
    errs = v(_spec({**good, "node": "nope"}), topo)
    assert len(errs) == 1 and "nope" in errs[0]
    errs = v(_spec({**good, "interfaces": ["Ethernet0", "Ethernet99"]}), topo)
    assert len(errs) == 1 and "Ethernet99" in errs[0]


def test_definition_registered() -> None:
    eps = {e.name: e for e in entry_points(group="fabricgym.impairments")}
    loaded = eps["switch-ecn-mark-all"].load()
    assert loaded.name == "switch-ecn-mark-all"
    assert loaded is switch_ecn_mark_all_definition
    assert "not ECN-capable are dropped" in loaded.description
