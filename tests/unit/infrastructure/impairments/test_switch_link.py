"""switch-link: shut a switch's ports through its driver, verify the peers follow."""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, Iterator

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
from fabricgym._infrastructure.fabric.nos_adapter import NotSupportedByDriver
from fabricgym._infrastructure.fabric.switch_reads import AdminChange, PortState
from fabricgym._infrastructure.impairments.switch_link import (
    SwitchLink,
    switch_link_definition,
)

pytestmark = pytest.mark.unit

PORTS = ["Ethernet0", "Ethernet4", "Ethernet8"]


class FakeDriver:
    """Per-node port table; `follows` False keeps a peer's oper state up on shutdown."""

    def __init__(self) -> None:
        self.admin: dict[str, dict[str, bool]] = {}  # node -> port -> admin up
        self.oper: dict[str, dict[str, bool]] = {}
        self.calls: list[tuple[str, list[str], bool]] = []
        self.peers_stuck: set[tuple[str, str]] = set()
        self.links: dict[tuple[str, str], tuple[str, str]] = {}
        self.unsupported: set[str] = set()
        self.broken: set[str] = set()
        self.short = False
        # node -> bundle -> members; what `bundles_of` reports for the node.
        self.bundles: dict[str, dict[str, list[str]]] = {}
        # bundle -> scripted problem lists, consumed one per call; the last repeats.
        self.problems: dict[str, list[list[str]]] = {}
        self.bundle_calls: list[dict[str, list[str]]] = []
        self.bundles_unsupported = False

    def bundles_of(self, session: Any, ports: list[str]) -> dict[str, list[str]]:
        if self.bundles_unsupported:
            raise NotSupportedByDriver("bundles_of")
        return {
            b: list(m)
            for b, m in self.bundles.get(session.node, {}).items()
            if any(p in m for p in ports)
        }

    def bundle_problems(self, session: Any, bundles: dict[str, list[str]]) -> list[str]:
        self.bundle_calls.append(dict(bundles))
        out: list[str] = []
        for b in bundles:
            script = self.problems.get(b, [[]])
            out += script.pop(0) if len(script) > 1 else script[0]
        return out

    def add(self, node: str, port: str, admin_up: bool = True) -> None:
        self.admin.setdefault(node, {})[port] = admin_up
        self.oper.setdefault(node, {})[port] = admin_up

    def set_admin_state(self, session: Any, ports: list[str], up: bool) -> list[AdminChange]:
        node = session.node
        self.calls.append((node, list(ports), up))
        if self.short:
            ports = ports[:-1]
        for p in ports:
            self.admin[node][p] = up
            self.oper[node][p] = up
            peer = self.links.get((node, p))
            if peer and peer not in self.peers_stuck:
                self.oper[peer[0]][peer[1]] = up
        return [AdminChange(p, datetime.now(UTC)) for p in ports]

    def oper_state(self, session: Any, ports: list[str]) -> list[PortState]:
        n = session.node
        if n in self.unsupported:
            raise NotSupportedByDriver("oper_state")
        if n in self.broken:
            raise OSError("link to device lost")
        return [PortState(p, self.admin[n][p], self.oper[n][p]) for p in ports]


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
        nodes=[node("leaf1"), node("spine1"), node("spine2")],
        links=[
            DeployedLink(
                src_node="leaf1", src_port="Ethernet0", dst_node="spine1", dst_port="Ethernet8"
            ),
            DeployedLink(
                src_node="leaf1", src_port="Ethernet4", dst_node="spine2", dst_port="Ethernet8"
            ),
            DeployedLink(
                src_node="spine1", src_port="Ethernet4", dst_node="leaf1", dst_port="Ethernet8"
            ),
        ],
    )


def _setup(**kw: Any) -> tuple[FakeDriver, SwitchLink]:
    topo = _topology()
    driver = FakeDriver()
    for p in PORTS:
        driver.add("leaf1", p)
    for n in ("spine1", "spine2"):
        driver.add(n, "Ethernet8")
        driver.add(n, "Ethernet4")
    driver.links = {
        ("leaf1", "Ethernet0"): ("spine1", "Ethernet8"),
        ("leaf1", "Ethernet4"): ("spine2", "Ethernet8"),
        ("leaf1", "Ethernet8"): ("spine1", "Ethernet4"),
    }

    @contextmanager
    def connect(node: str) -> Iterator[tuple[Any, Any]]:
        yield driver, Session(node)

    link = SwitchLink(topo, "leaf1", PORTS, connect=connect, **kw)
    return driver, link


def test_inject_issues_one_call_for_all_ports_and_records_each_change() -> None:
    driver, link = _setup()
    record = link.inject()
    assert driver.calls == [("leaf1", PORTS, False)]
    assert set(record.per_target) == set(PORTS)
    assert all(t.ok and t.completed_ns >= t.started_ns for t in record.per_target.values())
    assert record.detail == "down"


def test_restore_skips_a_port_that_was_admin_down_before() -> None:
    driver, link = _setup()
    driver.admin["leaf1"]["Ethernet4"] = False
    driver.oper["leaf1"]["Ethernet4"] = False
    link.inject()
    driver.calls.clear()
    link.restore()
    assert driver.calls == [("leaf1", ["Ethernet0", "Ethernet8"], True)]
    assert driver.admin["leaf1"]["Ethernet4"] is False
    link.verify()
    assert driver.oper["leaf1"]["Ethernet4"] is False


def test_restore_with_every_port_down_before_issues_no_call() -> None:
    driver, link = _setup()
    for p in PORTS:
        driver.admin["leaf1"][p] = False
        driver.oper["leaf1"][p] = False
    link.inject()
    driver.calls.clear()
    link.restore()
    assert driver.calls == []


def test_a_peer_that_never_went_down_is_recorded_by_restore_and_verify_still_returns() -> None:
    driver, link = _setup(verify_timeout_s=0.1)
    driver.peers_stuck.add(("spine2", "Ethernet8"))
    link.prepare()
    link.inject()
    restored = link.restore()
    assert link.peer_followed_down == {
        "spine1:Ethernet8": True,
        "spine2:Ethernet8": False,
        "spine1:Ethernet4": True,
    }
    assert json.loads(restored.detail)["peer_followed_down"] == link.peer_followed_down
    verified = link.verify()
    assert link.peer_followed_up == dict.fromkeys(link.peer_followed_down, True)
    assert json.loads(verified.detail)["peer_followed_up"] == link.peer_followed_up


def test_a_peer_that_does_not_come_back_is_recorded_not_raised() -> None:
    driver, link = _setup(verify_timeout_s=0.1)
    link.prepare()
    link.inject()
    link.restore()
    driver.oper["spine1"]["Ethernet8"] = False  # never recovers
    link.verify()
    assert link.peer_followed_up["spine1:Ethernet8"] is False
    assert link.peer_followed_up["spine2:Ethernet8"] is True


def test_a_peer_whose_driver_cannot_read_state_is_listed_with_its_reason() -> None:
    driver, link = _setup(verify_timeout_s=0.1)
    driver.unsupported.add("spine1")
    link.prepare()
    link.inject()
    restored = link.restore()
    verified = link.verify()
    for record in (restored, verified):
        assert "oper_state" in json.loads(record.detail)["peers_unreadable"]["spine1"]
    assert set(link.peer_followed_up) == {"spine2:Ethernet8"}


def test_a_peer_session_that_cannot_open_is_listed_with_its_reason() -> None:
    driver, link = _setup(verify_timeout_s=0.1)
    inner = link._connect

    @contextmanager
    def connect(node: str) -> Iterator[tuple[Any, Any]]:
        if node == "spine2":
            raise ValueError("credential 'c' is not in the store")
        with inner(node) as pair:
            yield pair

    link._connect = connect
    link.prepare()
    link.inject()
    link.restore()
    record = link.verify()
    assert "credential 'c'" in json.loads(record.detail)["peers_unreadable"]["spine2"]


def test_a_failing_peer_read_raises_from_verify_but_not_from_restore() -> None:
    driver, link = _setup(verify_timeout_s=0.1)
    link.prepare()
    link.inject()
    driver.broken.add("spine1")
    restored = link.restore()  # a restore is never blocked by a peer read
    assert "link to device lost" in json.loads(restored.detail)["peers_unreadable"]["spine1"]
    with pytest.raises(OSError, match="lost"):
        link.verify()


def test_a_driver_that_reports_fewer_ports_than_asked_fails_loudly() -> None:
    driver, link = _setup()
    driver.short = True
    with pytest.raises(RuntimeError, match="Ethernet8"):
        link.inject()


def test_recovery_restores_only_the_admin_up_ports_from_the_spec_alone() -> None:
    driver, link = _setup()
    driver.admin["leaf1"]["Ethernet4"] = False
    driver.oper["leaf1"]["Ethernet4"] = False
    link.prepare()
    link.inject()
    spec = json.loads(json.dumps(link.restore_spec()))
    assert spec["admin_up"] == ["Ethernet0", "Ethernet8"]
    rebuilt = switch_link_definition.from_restore_spec(spec, None)

    @contextmanager
    def connect(node: str) -> Iterator[tuple[Any, Any]]:
        yield driver, Session(node)

    rebuilt._connect = connect  # type: ignore[attr-defined]
    driver.calls.clear()
    rebuilt.restore()
    assert driver.calls == [("leaf1", ["Ethernet0", "Ethernet8"], True)]
    rebuilt.verify()


def test_without_a_credential_store_a_node_that_needs_none_still_opens() -> None:
    from unittest.mock import patch

    from fabricgym._domain.fabric.credentials import CredentialStore

    topo = _topology()
    topo = topo.model_copy(
        update={
            "platform": "containerlab",
            "nodes": [
                n.model_copy(update={"executor": ExecutorConfig.model_validate({"type": "docker"})})
                for n in topo.nodes
            ],
        }
    )
    link = SwitchLink(topo, "leaf1", PORTS, credentials=None)
    with patch("fabricgym._application.fabric_facade.node_driver") as nd:
        link._connect("leaf1")
    store = nd.call_args.args[2]
    assert nd.call_args.args[1] == "leaf1"
    assert isinstance(store, CredentialStore) and "c" not in store


def test_verify_after_restore_expects_the_prior_state() -> None:
    driver, link = _setup(verify_timeout_s=0.1)
    link.inject()
    link.restore()
    link.verify()
    assert all(link.peer_followed_up.values()) and len(link.peer_followed_up) == 3


def test_verify_fails_when_the_nodes_own_port_is_not_in_the_expected_state() -> None:
    driver, link = _setup(verify_timeout_s=0.1)
    link.inject()
    link.restore()
    driver.oper["leaf1"]["Ethernet0"] = False  # never comes back
    with pytest.raises(TimeoutError, match="Ethernet0"):
        link.verify()


def test_restore_spec_round_trips() -> None:
    driver, link = _setup()
    link.prepare()
    spec = link.restore_spec()
    spec = json.loads(json.dumps(spec))
    assert spec["node"] == "leaf1"
    assert spec["interfaces"] == PORTS
    assert spec["admin_up"] == PORTS
    rebuilt = switch_link_definition.from_restore_spec(spec, None)
    assert isinstance(rebuilt, SwitchLink)
    assert rebuilt.restore_spec() == spec


def _spec(target: dict[str, Any], params: dict[str, Any] | None = None) -> ImpairmentSpec:
    return ImpairmentSpec(name="x", kind="switch-link", target=target, params=params or {})


def test_validate_accepts_interfaces_in_the_link_table() -> None:
    topo = _topology()
    assert (
        switch_link_definition.validate(_spec({"node": "leaf1", "interfaces": PORTS}), topo) == []
    )


def test_validate_rejects_an_interface_not_in_the_link_table() -> None:
    errs = switch_link_definition.validate(
        _spec({"node": "leaf1", "interfaces": ["Ethernet0", "Ethernet99"]}), _topology()
    )
    assert any("Ethernet99" in e and "link" in e for e in errs)


def test_validate_rejects_bad_targets() -> None:
    topo = _topology()
    v = switch_link_definition.validate
    assert any("needs" in e for e in v(_spec({"node": "leaf1"}), topo))
    assert any("not in" in e for e in v(_spec({"node": "nope", "interfaces": ["x"]}), topo))
    assert any(
        "takes no params" in e
        for e in v(_spec({"node": "leaf1", "interfaces": ["Ethernet0"]}, {"a": 1}), topo)
    )
    assert any("at least one" in e for e in v(_spec({"node": "leaf1", "interfaces": []}), topo))


def test_validate_rejects_a_node_kind_no_driver_serves() -> None:
    topo = _topology()
    topo = topo.model_copy(
        update={"nodes": [n.model_copy(update={"kind": "nokind"}) for n in topo.nodes]}
    )
    errs = switch_link_definition.validate(
        _spec({"node": "leaf1", "interfaces": ["Ethernet0"]}), topo
    )
    assert any("nokind" in e for e in errs)


def test_validate_rejects_a_node_kind_without_a_driver() -> None:
    topo = _topology()
    topo = topo.model_copy(
        update={"nodes": [n.model_copy(update={"kind": "nxos-9300v"}) for n in topo.nodes]}
    )
    errs = switch_link_definition.validate(
        _spec({"node": "leaf1", "interfaces": ["Ethernet0"]}), topo
    )
    assert any("nxos-9300v" in e and "fabricgym.nxos" in e and "no driver" in e for e in errs)


def test_the_definition_declares_its_fidelity_and_one_deadline() -> None:
    assert switch_link_definition.name == "switch-link"
    assert switch_link_definition.vendor == "fabricgym"
    assert switch_link_definition.actuation_fidelity_s == 2.0
    from fabricgym._infrastructure.impairments import switch_link

    assert switch_link_definition.verify_timeout_s == max(
        switch_link.VERIFY_TIMEOUT_S, switch_link.BUNDLE_VERIFY_TIMEOUT_S
    )
    assert switch_link.BUNDLE_VERIFY_TIMEOUT_S == 60.0


def _with_bundle(**kw: Any) -> tuple[FakeDriver, SwitchLink]:
    driver, link = _setup(**kw)
    driver.bundles = {"leaf1": {"PortChannel1": ["Ethernet0", "Ethernet4"]}}
    return driver, link


def test_healthy_bundle_is_waited_on() -> None:
    driver, link = _with_bundle()
    driver.problems = {
        "PortChannel1": [[], ["Ethernet0 not selected"], ["Ethernet0 not selected"], []]
    }
    link.inject()
    link.restore()
    record = link.verify()
    reformed = json.loads(record.detail)["bundles_reformed"]
    assert set(reformed) == {"PortChannel1"}
    assert isinstance(reformed["PortChannel1"], float) and reformed["PortChannel1"] >= 0


def test_bundle_degraded_before_inject_not_waited_on() -> None:
    driver, link = _with_bundle()
    driver.problems = {"PortChannel1": [["Ethernet0 not selected"]]}
    link.inject()
    assert link.restore_spec()["bundles"] == {}
    driver.bundle_calls.clear()
    link.restore()
    record = link.verify()
    assert driver.bundle_calls == []
    assert json.loads(record.detail)["bundles_reformed"] == {}


def test_bundle_timeout_names_bundle_and_problems() -> None:
    driver, link = _with_bundle(bundle_timeout_s=0.05)
    link.prepare()
    driver.problems = {"PortChannel1": [["Ethernet0 not selected"]]}
    link.inject()
    link.restore()
    with pytest.raises(TimeoutError, match="PortChannel1.*Ethernet0 not selected"):
        link.verify()


def test_a_port_failure_is_reported_before_a_bundle_timeout() -> None:
    driver, link = _with_bundle(verify_timeout_s=0.05, bundle_timeout_s=0.05)
    link.prepare()
    driver.problems = {"PortChannel1": [["Ethernet0 not selected"]]}
    link.inject()
    link.restore()
    driver.oper["leaf1"]["Ethernet8"] = False
    with pytest.raises(TimeoutError, match="Ethernet8"):
        link.verify()


def test_bundles_of_not_supported_is_recorded() -> None:
    driver, link = _with_bundle()
    driver.bundles_unsupported = True
    link.inject()
    link.restore()
    record = link.verify()
    detail = json.loads(record.detail)
    assert "bundles_of" in detail["bundles_unknown"]
    assert detail["bundles_reformed"] == {}
    assert "bundles_unknown" in link.restore_spec()


def test_all_members_shut_waits_for_all() -> None:
    driver, link = _with_bundle()
    driver.problems = {"PortChannel1": [[], ["Ethernet0 not selected"], []]}
    link.inject()
    spec = link.restore_spec()
    assert spec["bundles"] == {"PortChannel1": ["Ethernet0", "Ethernet4"]}
    link.restore()
    driver.bundle_calls.clear()
    link.verify()
    assert driver.bundle_calls and all(list(c) == ["PortChannel1"] for c in driver.bundle_calls)


def test_restore_spec_round_trips_bundles() -> None:
    driver, link = _with_bundle()
    link.prepare()
    spec = json.loads(json.dumps(link.restore_spec()))
    assert spec["bundles"] == {"PortChannel1": ["Ethernet0", "Ethernet4"]}
    rebuilt = switch_link_definition.from_restore_spec(spec, None)

    @contextmanager
    def connect(node: str) -> Iterator[tuple[Any, Any]]:
        yield driver, Session(node)

    rebuilt._connect = connect  # type: ignore[attr-defined]
    driver.problems = {"PortChannel1": [["Ethernet0 not selected"], []]}
    rebuilt.restore()
    driver.bundle_calls.clear()
    record = rebuilt.verify()
    assert driver.bundle_calls
    assert set(json.loads(record.detail)["bundles_reformed"]) == {"PortChannel1"}
    assert rebuilt.restore_spec() == spec


def test_bundles_not_read_stay_not_read_through_the_restore_spec() -> None:
    driver, link = _with_bundle()
    spec = json.loads(json.dumps(link.restore_spec()))
    assert spec["bundles"] is None  # not read is not "none"
    rebuilt = switch_link_definition.from_restore_spec(spec, None)

    @contextmanager
    def connect(node: str) -> Iterator[tuple[Any, Any]]:
        yield driver, Session(node)

    rebuilt._connect = connect  # type: ignore[attr-defined]
    assert rebuilt.restore_spec()["bundles"] is None
    rebuilt.prepare()  # reads them, as a freshly built adapter does
    assert rebuilt.restore_spec()["bundles"] == {"PortChannel1": ["Ethernet0", "Ethernet4"]}


def test_a_bad_port_fails_verify_at_its_own_deadline_not_the_bundles() -> None:
    driver, link = _with_bundle(verify_timeout_s=0.05, bundle_timeout_s=30.0)
    link.prepare()
    driver.problems = {"PortChannel1": [["Ethernet0 not selected"]]}
    link.inject()
    link.restore()
    driver.oper["leaf1"]["Ethernet8"] = False
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="Ethernet8"):
        link.verify()
    assert time.monotonic() - started < 5.0
