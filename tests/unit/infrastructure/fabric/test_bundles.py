from typing import Any

import pytest

from fabricgym._domain.fabric.desired import (
    DesiredBundle,
    DesiredInterface,
    DesiredVlanMember,
    LiveBundle,
    LiveNodeState,
    NodeDesiredState,
)
from fabricgym._infrastructure.fabric.addressing import AddressPlan
from fabricgym._infrastructure.fabric.bundles import resolve_bundles
from fabricgym._infrastructure.fabric.desired_state import build_desired_states
from fabricgym._infrastructure.fabric.nos.ixos import IxOSAdapter
from fabricgym._infrastructure.fabric.nos.linux import LinuxAdapter
from fabricgym._infrastructure.fabric.nos_adapter import NotSupportedByDriver
from fabricgym.sonic.driver import SONiCDriver
from tests.unit.infrastructure.fabric.conftest import _with_kind
from tests.unit.infrastructure.fabric.test_bound_validation import _bundle_bound

pytestmark = pytest.mark.unit


def _desired(*groups: list[str]) -> NodeDesiredState:
    bundles = [
        DesiredBundle(name=f"PortChannel{int(g[0].removeprefix('Ethernet'))}", members=g)
        for g in groups
    ]
    return NodeDesiredState(
        node="leaf1",
        kind="sonic",
        interfaces=[DesiredInterface(name=p) for g in groups for p in g],
        vlans=[3],
        bundles=bundles,
        vlan_members=[DesiredVlanMember(vlan=3, port=b.name) for b in bundles],
    )


def _live(holding: dict[str, str], names: list[str] | None = None) -> LiveNodeState:
    bundles = {
        name: LiveBundle(
            fields={}, members=[p for p, b in holding.items() if b == name], interface=None
        )
        for name in set(holding.values())
    }
    return LiveNodeState(
        port_bundles=holding,
        bundles=bundles,
        bundle_names=names if names is not None else sorted(bundles),
    )


def _names(state: NodeDesiredState) -> list[str]:
    return [b.name for b in state.bundles]


def test_resolve_reuses_bundle_holding_our_ports() -> None:
    out = resolve_bundles(
        _desired(["Ethernet40", "Ethernet44"]),
        _live({"Ethernet40": "PortChannel5", "Ethernet44": "PortChannel5"}),
    )
    assert _names(out) == ["PortChannel5"]
    assert [m.port for m in out.vlan_members] == ["PortChannel5"]


def test_resolve_lowest_member_wins_across_two_bundles() -> None:
    out = resolve_bundles(
        _desired(["Ethernet40", "Ethernet44"]),
        _live({"Ethernet40": "PortChannel5", "Ethernet44": "PortChannel7"}),
    )
    assert _names(out) == ["PortChannel5"]


def test_resolve_default_name_taken_picks_next_free() -> None:
    out = resolve_bundles(
        _desired(["Ethernet40", "Ethernet44"]),
        _live({}, names=["PortChannel40"]),
    )
    assert _names(out) == ["PortChannel41"]
    assert [m.port for m in out.vlan_members] == ["PortChannel41"]


def test_resolve_keeps_default_when_free() -> None:
    out = resolve_bundles(_desired(["Ethernet40", "Ethernet44"]), _live({}, names=["PortChannel3"]))
    assert _names(out) == ["PortChannel40"]


def test_resolve_one_bundle_spanning_two_groups() -> None:
    out = resolve_bundles(
        _desired(["Ethernet40", "Ethernet44"], ["Ethernet48", "Ethernet52"]),
        _live({"Ethernet40": "PortChannel5", "Ethernet48": "PortChannel5"}),
    )
    assert _names(out) == ["PortChannel5", "PortChannel48"]
    assert [m.port for m in out.vlan_members] == ["PortChannel5", "PortChannel48"]


def test_resolve_spanning_bundle_goes_to_group_with_its_lowest_member() -> None:
    # PortChannel5 holds Ethernet44 (group B) and Ethernet50 (group A, whose
    # lowest member Ethernet40 is not in it): group B holds its lowest member.
    out = resolve_bundles(
        _desired(["Ethernet40", "Ethernet50"], ["Ethernet44", "Ethernet52"]),
        _live({"Ethernet44": "PortChannel5", "Ethernet50": "PortChannel5"}),
    )
    assert _names(out) == ["PortChannel40", "PortChannel5"]


def test_resolve_does_not_reuse_claimed_name_for_default() -> None:
    # Group B's default PortChannel48 is a live bundle that group A claims.
    out = resolve_bundles(
        _desired(["Ethernet40", "Ethernet44"], ["Ethernet48", "Ethernet52"]),
        _live({"Ethernet40": "PortChannel48"}, names=["PortChannel48"]),
    )
    assert _names(out) == ["PortChannel48", "PortChannel49"]


def test_resolve_swapped_names_are_not_chained() -> None:
    out = resolve_bundles(
        _desired(["Ethernet40", "Ethernet44"], ["Ethernet48", "Ethernet52"]),
        _live({"Ethernet48": "PortChannel40"}, names=["PortChannel40"]),
    )
    assert _names(out) == ["PortChannel41", "PortChannel40"]
    assert [m.port for m in out.vlan_members] == ["PortChannel41", "PortChannel40"]


def test_resolve_exhausted_raises() -> None:
    desired = _desired(["Ethernet9998", "Ethernet9999"])
    names = ["PortChannel9998", "PortChannel9999"]
    with pytest.raises(ValueError, match="PortChannel"):
        resolve_bundles(desired, _live({}, names=names))


def test_resolve_no_bundles_is_identity() -> None:
    desired = NodeDesiredState(node="n", kind="sonic")
    assert resolve_bundles(desired, LiveNodeState()) == desired


class TestConvergedRedeploy:
    """After a bundled deploy, the next deploy finds nothing to do: discovery
    matches the VLAN membership under the bundle's resolved name, which
    differs from the default when the default was taken."""

    _BASELINE: dict[str, dict[str, dict[str, str]]] = {
        "PORT": {
            "Ethernet40": {"mtu": "1500", "admin_status": "up", "lanes": "1"},
            "Ethernet44": {"mtu": "1500", "admin_status": "up", "lanes": "2"},
            "Ethernet99": {"mtu": "9100", "admin_status": "up", "lanes": "3"},
        },
        "VLAN": {"Vlan3": {"vlanid": "3"}},
        "VLAN_MEMBER": {"Vlan3|Ethernet40": {"tagging_mode": "untagged"}},
        "PORTCHANNEL": {"PortChannel40": {"mtu": "9100", "admin_status": "up"}},
        "PORTCHANNEL_MEMBER": {"PortChannel40|Ethernet99": {}},
    }

    def _desired(self) -> NodeDesiredState:
        return NodeDesiredState(
            node="leaf1",
            kind="sonic",
            interfaces=[
                DesiredInterface(name="Ethernet40", mtu=9100),
                DesiredInterface(name="Ethernet44", mtu=9100),
            ],
            vlans=[3],
            bundles=[
                DesiredBundle(name="PortChannel40", members=["Ethernet40", "Ethernet44"], mtu=9100)
            ],
            vlan_members=[DesiredVlanMember(vlan=3, port="PortChannel40")],
        )

    def _deployed(self) -> dict[str, Any]:
        """CONFIG_DB after the first deploy's plan ran: members at the bundle
        MTU, the new bundle as `config portchannel add` writes it, members
        joined, the bundle (not the port) in the VLAN."""
        import copy

        post = copy.deepcopy(self._BASELINE)
        post["PORT"]["Ethernet40"]["mtu"] = "9100"
        post["PORT"]["Ethernet44"]["mtu"] = "9100"
        post["PORTCHANNEL"]["PortChannel41"] = {
            "admin_status": "up",
            "mtu": "9100",
            "lacp_key": "auto",
            "fast_rate": "false",
            "min_links": "1",
        }
        post["PORTCHANNEL_MEMBER"]["PortChannel41|Ethernet40"] = {}
        post["PORTCHANNEL_MEMBER"]["PortChannel41|Ethernet44"] = {}
        post["VLAN_MEMBER"] = {"Vlan3|PortChannel41": {"tagging_mode": "untagged"}}
        return post

    def test_first_deploy_resolves_past_the_taken_default(self):
        from fabricgym.sonic import state as sonic_state

        desired = self._desired()
        live = sonic_state.discover_desired_scope(self._BASELINE, desired)
        assert resolve_bundles(desired, live).bundles[0].name == "PortChannel41"

    def test_redeploy_diff_is_empty_and_attestation_clean(self):
        from fabricgym._infrastructure.fabric.attestation import attest_full
        from fabricgym._infrastructure.fabric.state_diff import compute_state_diff
        from fabricgym.sonic import state as sonic_state
        from fabricgym.sonic.attest import attest_owned

        post = self._deployed()
        desired = self._desired()
        live = sonic_state.discover_desired_scope(post, desired)
        resolved = resolve_bundles(desired, live)
        assert resolved.bundles[0].name == "PortChannel41"
        assert resolved.vlan_members == [DesiredVlanMember(vlan=3, port="PortChannel41")]

        diff = compute_state_diff(resolved, live)
        assert diff.is_empty(), (diff.ops, diff.conflicts)

        target = sonic_state.render_replace_config(post, resolved)
        owned = attest_owned(post, target, resolved)
        assert owned.ok(), owned.diff_lines
        full = attest_full(post, target)
        assert full.ok(), full.diff_lines


@pytest.fixture
def bundle_driver(monkeypatch, acme_registry):
    """The injected acme driver names bundles `Bundle-7`, then `Bundle-8`."""
    # The fixture's own driver class: conftest is loaded by pytest under its own
    # module name, so importing the class by path would give a second copy.
    driver = acme_registry.definition_for_kind("acme").driver
    monkeypatch.setattr(driver, "bundle_name", lambda self, members: "Bundle-7", raising=False)
    monkeypatch.setattr(
        driver,
        "next_bundle_name",
        lambda self, default, taken: "Bundle-8" if default in taken else default,
        raising=False,
    )


def test_build_desired_states_names_bundles_through_the_driver(bundle_driver) -> None:
    bound = _with_kind(_bundle_bound(), "leaf1", "acme")
    leaf = build_desired_states(bound, AddressPlan())["leaf1"]
    assert _names(leaf) == ["Bundle-7"]
    assert [m.port for m in leaf.vlan_members if m.port.startswith("Bundle")] == ["Bundle-7"]


def test_resolve_bundles_asks_the_driver_for_the_next_name(bundle_driver) -> None:
    desired = _desired(["Ethernet40", "Ethernet44"]).model_copy(update={"kind": "acme"})
    desired = desired.model_copy(
        update={
            "bundles": [b.model_copy(update={"name": "Bundle-7"}) for b in desired.bundles],
            "vlan_members": [DesiredVlanMember(vlan=3, port="Bundle-7")],
        }
    )
    out = resolve_bundles(desired, _live({}, names=["Bundle-7"]))
    assert _names(out) == ["Bundle-8"]
    assert [m.port for m in out.vlan_members] == ["Bundle-8"]


def test_resolve_bundles_without_bundles_never_asks_a_driver() -> None:
    desired = NodeDesiredState(node="h1", kind="linux", interfaces=[DesiredInterface(name="eth0")])
    assert resolve_bundles(desired, _live({})) is desired


@pytest.mark.parametrize("adapter", [LinuxAdapter, IxOSAdapter])
def test_drivers_without_bundles_refuse_naming(adapter) -> None:
    with pytest.raises(NotSupportedByDriver, match="bundle_name") as exc:
        adapter().bundle_name(["eth0", "eth1"])
    assert exc.value.method == "bundle_name"
    with pytest.raises(NotSupportedByDriver, match="next_bundle_name"):
        adapter().next_bundle_name("x", set())


def test_sonic_driver_names_after_the_lowest_member() -> None:
    assert SONiCDriver().bundle_name(["Ethernet84", "Ethernet80"]) == "PortChannel80"


def test_sonic_driver_next_name_and_exhaustion_text() -> None:
    d = SONiCDriver()
    assert d.next_bundle_name("PortChannel40", {"PortChannel40"}) == "PortChannel41"
    with pytest.raises(ValueError, match="no free PortChannel name from PortChannel9999 up to"):
        d.next_bundle_name("PortChannel9999", {"PortChannel9999"})
