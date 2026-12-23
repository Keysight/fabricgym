"""Attestation: pure config_db diff evidence (docs/site/contributing/design/desired-state-deploy.md#attestation)."""

from typing import Any

import pytest

from fabricgym._domain.fabric.desired import (
    DesiredBundle,
    DesiredInterface,
    NodeDesiredState,
)
from fabricgym._infrastructure.fabric.attestation import attest_full
from fabricgym.sonic.attest import attest_owned

pytestmark = pytest.mark.unit


def _desired() -> NodeDesiredState:
    return NodeDesiredState(
        node="leaf1",
        kind="sonic",
        interfaces=[DesiredInterface(name="Ethernet0", mtu=9100)],
        vlans=[3],
    )


class TestAttestFull:
    def test_identical_is_ok(self):
        db = {"PORT": {"Ethernet0": {"mtu": "9100"}}, "VLAN": {"Vlan3": {"vlanid": "3"}}}
        result = attest_full(db, db)
        assert result.ok() and result.scope == "full"

    def test_any_table_key_difference_fails(self):
        live = {"AAA": {"authentication": {"login": "local"}}}
        target = {"AAA": {"authentication": {"login": "tacacs+"}}}
        result = attest_full(live, target)
        assert not result.ok()
        assert result.diff_lines == [
            "AAA|authentication: live={'login': 'local'} intended={'login': 'tacacs+'}"
        ]

    def test_missing_key_on_either_side_fails(self):
        assert not attest_full({}, {"VLAN": {"Vlan3": {"vlanid": "3"}}}).ok()
        assert not attest_full({"VLAN": {"Vlan3": {"vlanid": "3"}}}, {}).ok()


class TestAttestOwned:
    def test_owned_mismatch_fails(self):
        live = {"VLAN": {}, "PORT": {"Ethernet0": {"mtu": "1500"}}}
        target = {"VLAN": {"Vlan3": {"vlanid": "3"}}, "PORT": {"Ethernet0": {"mtu": "9100"}}}
        result = attest_owned(live, target, _desired())
        assert not result.ok() and result.scope == "owned"

    def test_unowned_difference_is_informational_only(self):
        live = {"AAA": {"authentication": {"login": "local"}}}
        target = {"AAA": {"authentication": {"login": "tacacs+"}}}
        result = attest_owned(live, target, _desired())
        assert result.ok()
        assert result.info_lines  # reported, not failed

    def test_unowned_port_fields_never_fail(self):
        live = {"PORT": {"Ethernet0": {"mtu": "9100", "speed": "100000"}}}
        target = {"PORT": {"Ethernet0": {"mtu": "9100", "speed": "40000"}}}
        assert attest_owned(live, target, _desired()).ok()


class TestBundleScope:
    def _bundled(self) -> NodeDesiredState:
        return NodeDesiredState(
            node="leaf1",
            kind="sonic",
            interfaces=[DesiredInterface(name="Ethernet40"), DesiredInterface(name="Ethernet44")],
            bundles=[
                DesiredBundle(name="PortChannel5", members=["Ethernet40", "Ethernet44"], mtu=9100)
            ],
        )

    def test_only_owned_bundle_fields_are_policed(self):
        before = {"PORTCHANNEL": {"PortChannel5": {"mtu": "1500", "min_links": "1"}}}
        after = {"PORTCHANNEL": {"PortChannel5": {"mtu": "9100", "min_links": "2"}}}
        result = attest_owned(before, after, self._bundled())
        assert result.diff_lines == ["PORTCHANNEL|PortChannel5|mtu: intended='9100' live='1500'"]
        assert not any("min_links" in line for line in result.diff_lines)

    def test_unrelated_bundle_is_informational(self):
        before = {"PORTCHANNEL": {"PortChannel80": {"mtu": "1500"}}}
        after = {"PORTCHANNEL": {"PortChannel80": {"mtu": "9100"}}}
        result = attest_owned(before, after, self._bundled())
        assert result.diff_lines == []
        assert result.info_lines


class TestBundleMtuChange:
    """A deployed bundle's MTU change touches only PORTCHANNEL|mtu: SONiC does
    not rewrite its members' PORT rows, so attestation must not police them."""

    _LIVE: dict[str, Any] = {
        "PORT": {
            "Ethernet40": {"mtu": "9100", "admin_status": "up", "lanes": "1"},
            "Ethernet44": {"mtu": "9100", "admin_status": "up", "lanes": "2"},
        },
        "VLAN": {"Vlan10": {"vlanid": "10"}},
        "VLAN_MEMBER": {"Vlan10|PortChannel40": {"tagging_mode": "untagged"}},
        "PORTCHANNEL": {
            "PortChannel40": {
                "mtu": "9100",
                "admin_status": "up",
                "min_links": "1",
                "lacp_key": "auto",
                "fast_rate": "false",
            }
        },
        "PORTCHANNEL_MEMBER": {"PortChannel40|Ethernet40": {}, "PortChannel40|Ethernet44": {}},
    }

    def _desired(self) -> NodeDesiredState:
        from fabricgym._domain.fabric.desired import DesiredVlanMember

        return NodeDesiredState(
            node="leaf1",
            kind="sonic",
            interfaces=[
                DesiredInterface(name="Ethernet40", mtu=9000),
                DesiredInterface(name="Ethernet44", mtu=9000),
            ],
            vlans=[10],
            vlan_members=[DesiredVlanMember(vlan=10, port="PortChannel40")],
            bundles=[
                DesiredBundle(name="PortChannel40", members=["Ethernet40", "Ethernet44"], mtu=9000)
            ],
        )

    def _post_apply(self) -> tuple[dict, NodeDesiredState]:
        import copy

        from fabricgym._infrastructure.fabric.bundles import resolve_bundles
        from fabricgym._infrastructure.fabric.state_diff import compute_state_diff
        from fabricgym.sonic import state as sonic_state

        desired = self._desired()
        live = sonic_state.discover_desired_scope(self._LIVE, desired)
        desired = resolve_bundles(desired, live)
        diff = compute_state_diff(desired, live, force=True)
        commands = sonic_state.plan_merge_commands(diff, desired).commands
        assert commands == ["sonic-db-cli CONFIG_DB HSET 'PORTCHANNEL|PortChannel40' mtu 9000"]
        post = copy.deepcopy(self._LIVE)
        post["PORTCHANNEL"]["PortChannel40"]["mtu"] = "9000"  # what the HSET does
        return post, desired

    def test_permissive_owned_attestation_is_clean(self):
        from fabricgym.sonic import state as sonic_state

        post, desired = self._post_apply()
        target = sonic_state.render_replace_config(self._LIVE, desired)
        result = attest_owned(post, target, desired)
        assert result.ok(), result.diff_lines

    def test_strict_full_attestation_is_clean(self):
        from fabricgym.sonic import state as sonic_state

        post, desired = self._post_apply()
        # The strict anchor already holds the bundle (hand-made, or reused),
        # so the target must not move member PORT mtu.
        target = sonic_state.render_replace_config(self._LIVE, desired)
        result = attest_full(post, target)
        assert result.ok(), result.diff_lines

    def test_strict_anchor_without_bundle_reloads_once_then_converges(self):
        import copy

        from fabricgym.sonic import state as sonic_state

        # Known limitation: strict renders its target from the frozen pre-deploy
        # anchor, which never holds a bundle core created in an earlier deploy.
        # Its members' PORT mtu is therefore patched to the bundle's, while live
        # keeps the old value: attest_full diffs, strict falls back to one reload.
        post, desired = self._post_apply()
        anchor = copy.deepcopy(self._LIVE)
        for table in ("PORTCHANNEL", "PORTCHANNEL_MEMBER", "VLAN_MEMBER"):
            del anchor[table]
        target = sonic_state.render_replace_config(anchor, desired)
        result = attest_full(post, target)
        assert not result.ok()
        for member in ("Ethernet40", "Ethernet44"):
            assert any(
                line.startswith(f"PORT|{member}:")
                and "'mtu': '9100'" in line
                and "'mtu': '9000'" in line
                for line in result.diff_lines
            ), result.diff_lines

        # After the reload the live config is the target, so attestation converges.
        assert attest_full(copy.deepcopy(target), target).ok()
