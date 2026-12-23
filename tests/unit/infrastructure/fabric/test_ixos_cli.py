"""Unit tests for the AresONE chassis CLI helpers in `ixos_cli`."""

from __future__ import annotations

import subprocess
from unittest.mock import MagicMock, patch

import pytest

from fabricgym._domain.fabric.credentials import PasswordCredential
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.inventory import (
    InventoryDefaults,
    InventoryNode,
    InventoryNodeGroup,
    PhysicalInventory,
)
from fabricgym._infrastructure.fabric import ixos_cli


def _completed(stdout: str, returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args="cmd", returncode=returncode, stdout=stdout, stderr="")


def _cred() -> PasswordCredential:
    return PasswordCredential(username="admin", password="admin")


class TestCheckLldpPeerInfo:
    def test_returns_true_on_enabled_output(self, monkeypatch):
        executor = MagicMock()
        executor.execute_single.return_value = _completed(
            "lldp-peer-info status: enabled for all ports.\n"
        )
        monkeypatch.setattr(ixos_cli, "ManagedSSHExecutor", lambda **_: executor)

        assert ixos_cli.check_lldp_peer_info("ares1", _cred()) is True
        executor.execute_single.assert_called_once_with("show lldp-peer-info status")

    def test_returns_false_on_disabled_output(self, monkeypatch):
        executor = MagicMock()
        executor.execute_single.return_value = _completed(
            "lldp-peer-info status: disabled for all ports.\n"
        )
        monkeypatch.setattr(ixos_cli, "ManagedSSHExecutor", lambda **_: executor)

        assert ixos_cli.check_lldp_peer_info("ares1", _cred()) is False

    def test_returns_none_on_unparseable(self, monkeypatch):
        executor = MagicMock()
        executor.execute_single.return_value = _completed(
            "garbage output that mentions neither token\n"
        )
        monkeypatch.setattr(ixos_cli, "ManagedSSHExecutor", lambda **_: executor)

        assert ixos_cli.check_lldp_peer_info("ares1", _cred()) is None


class TestEnableLldpPeerInfo:
    _ENABLED_OUTPUT = (
        "Warning: In order for the settings to be applied, IxServer will be restarted "
        "and all users disconnected.\n"
        "Are you sure you want to restart IxServer?\n"
        "[yes/NO]:  yes\n"
        "Successfully enabled lldp peer info discovery for all ports.\n"
        "Restarting IxServer...\n"
    )

    def test_feeds_yes_to_prompt_and_succeeds(self, monkeypatch):
        executor = MagicMock()
        executor.execute_single_with_prompt.return_value = _completed(self._ENABLED_OUTPUT)
        monkeypatch.setattr(ixos_cli, "ManagedSSHExecutor", lambda **_: executor)

        ixos_cli.enable_lldp_peer_info("ares1", _cred())
        executor.execute_single_with_prompt.assert_called_once_with(
            "set lldp-peer-info enabled",
            prompt_re=r"\[yes/NO\]:",
            response="yes",
            timeout=60,
        )

    def test_raises_when_chassis_does_not_confirm(self, monkeypatch):
        executor = MagicMock()
        executor.execute_single_with_prompt.return_value = _completed(
            "Error: something unexpected happened.\n", returncode=1
        )
        monkeypatch.setattr(ixos_cli, "ManagedSSHExecutor", lambda **_: executor)

        with pytest.raises(RuntimeError, match="did not confirm lldp-peer-info enable"):
            ixos_cli.enable_lldp_peer_info("ares1", _cred())


class TestWaitForChassisUp:
    # Real chassis output is "Chassis status: READY" once boot completes
    # (preceded by "Chassis status: BOOTING" during the IxServer restart).
    _READY_OUTPUT = "Chassis status: READY\n"
    _BOOTING_OUTPUT = "Chassis status: BOOTING\n"

    def test_returns_true_when_ready_on_first_poll(self, monkeypatch):
        executor = MagicMock()
        executor.execute_single.return_value = _completed(self._READY_OUTPUT)
        monkeypatch.setattr(ixos_cli, "ManagedSSHExecutor", lambda **_: executor)

        assert (
            ixos_cli.wait_for_chassis_up("ares1", _cred(), timeout_s=1.0, poll_interval_s=0.1)
            is True
        )

    def test_booting_does_not_count_as_up(self, monkeypatch):
        executor = MagicMock()
        executor.execute_single.return_value = _completed(self._BOOTING_OUTPUT)
        monkeypatch.setattr(ixos_cli, "ManagedSSHExecutor", lambda **_: executor)

        assert (
            ixos_cli.wait_for_chassis_up("ares1", _cred(), timeout_s=0.2, poll_interval_s=0.05)
            is False
        )

    def test_returns_false_on_timeout(self, monkeypatch):
        executor = MagicMock()
        executor.execute_single.side_effect = RuntimeError("connection refused")
        monkeypatch.setattr(ixos_cli, "ManagedSSHExecutor", lambda **_: executor)

        assert (
            ixos_cli.wait_for_chassis_up("ares1", _cred(), timeout_s=0.2, poll_interval_s=0.05)
            is False
        )


class TestPrecheckInventoryChassis:
    def _inv(self) -> PhysicalInventory:
        return PhysicalInventory(
            name="lab",
            defaults=InventoryDefaults(kind="sonic", credentials="sonic-admin"),
            nodes={
                "leaf-a": InventoryNode(role=NodeRole.LEAF, host="leaf-a.test"),
                "aresone-p1": InventoryNode(
                    role=NodeRole.HOST,
                    kind="ixos",
                    credentials="ares-admin",
                    chassis="aresone1",
                    host="ares1-my24340022",
                    ports=["1.1"],
                ),
                "aresone-p2": InventoryNode(
                    role=NodeRole.HOST,
                    kind="ixos",
                    credentials="ares-admin",
                    chassis="aresone1",
                    host="ares1-my24340022",
                    ports=["1.2"],
                ),
            },
        )

    def test_groups_siblings_and_checks_once_per_chassis(self, monkeypatch):
        calls: list[str] = []

        def fake_check(host, _credential):
            calls.append(host)
            return True

        monkeypatch.setattr(ixos_cli, "check_lldp_peer_info", fake_check)
        creds = {"ares-admin": _cred()}

        results = ixos_cli.precheck_inventory_chassis(self._inv(), creds)
        assert len(results) == 1
        assert results[0].chassis_tag == "aresone1"
        assert results[0].enabled is True
        assert results[0].error is None
        assert calls == ["ares1-my24340022"]

    def test_missing_credential_reported_as_error(self, monkeypatch):
        monkeypatch.setattr(
            ixos_cli,
            "check_lldp_peer_info",
            lambda *_: pytest.fail("check should not run without credentials"),
        )
        creds: dict = {}

        results = ixos_cli.precheck_inventory_chassis(self._inv(), creds)
        assert len(results) == 1
        assert results[0].enabled is None
        assert results[0].error is not None
        assert "ares-admin" in results[0].error

    def test_ssh_failure_reported_as_error(self, monkeypatch):
        def boom(*_args, **_kwargs):
            raise RuntimeError("connection refused")

        monkeypatch.setattr(ixos_cli, "check_lldp_peer_info", boom)
        creds = {"ares-admin": _cred()}

        results = ixos_cli.precheck_inventory_chassis(self._inv(), creds)
        assert results[0].enabled is None
        assert results[0].error == "connection refused"

    def test_no_ixos_inventory_returns_empty(self, monkeypatch):
        inv = PhysicalInventory(
            name="lab",
            defaults=InventoryDefaults(kind="sonic", credentials="sonic-admin"),
            nodes={
                "leaf-a": InventoryNode(role=NodeRole.LEAF, host="leaf-a.test"),
                "host0": InventoryNode(
                    role=NodeRole.HOST, kind="linux", credentials="box", host="host0"
                ),
            },
        )
        with patch.object(ixos_cli, "check_lldp_peer_info", side_effect=AssertionError):
            results = ixos_cli.precheck_inventory_chassis(inv, {})
        assert results == []

    def test_unexpanded_node_group_is_checked(self, monkeypatch):
        # discover runs before expansion, so an ixos chassis declared via
        # node_groups must still be probed — otherwise a chassis with
        # lldp-peer-info disabled silently falls through and discover
        # later fails with a misleading "no LLDP peers" error.
        inv = PhysicalInventory(
            name="lab",
            defaults=InventoryDefaults(kind="sonic", credentials="sonic-admin"),
            nodes={
                "leaf-a": InventoryNode(role=NodeRole.LEAF, host="leaf-a.test"),
            },
            node_groups={
                "aresone1": InventoryNodeGroup(
                    role=NodeRole.HOST,
                    kind="ixos",
                    credentials="ares-admin",
                    host="ares1-my24340022.test",
                    port_count=8,
                ),
            },
        )
        calls: list[str] = []

        def fake_check(host, _credential):
            calls.append(host)
            return False

        monkeypatch.setattr(ixos_cli, "check_lldp_peer_info", fake_check)
        creds = {"ares-admin": _cred()}

        results = ixos_cli.precheck_inventory_chassis(inv, creds)
        assert len(results) == 1
        assert results[0].chassis_tag == "aresone1"
        assert results[0].host == "ares1-my24340022.test"
        assert results[0].enabled is False
        assert results[0].error is None
        # The caller (fabric.discover) needs to be able to look up the credential
        # to run enable_lldp_peer_info; node_groups aren't in `inventory.nodes`,
        # so inventory.credentials_for(sibling_key) can't help — the precheck
        # itself must surface the resolved credential ref.
        assert results[0].cred_ref == "ares-admin"
        assert calls == ["ares1-my24340022.test"]

    def test_group_chassis_not_double_checked_when_sibling_present(self, monkeypatch):
        # If a group AND an explicit sibling node share a chassis tag, the
        # chassis should be probed exactly once.
        inv = PhysicalInventory(
            name="lab",
            defaults=InventoryDefaults(kind="sonic", credentials="sonic-admin"),
            nodes={
                "aresone1-p1": InventoryNode(
                    role=NodeRole.HOST,
                    kind="ixos",
                    credentials="ares-admin",
                    chassis="aresone1",
                    host="ares1-my24340022.test",
                    ports=["1.1"],
                ),
            },
            node_groups={
                "aresone1": InventoryNodeGroup(
                    role=NodeRole.HOST,
                    kind="ixos",
                    credentials="ares-admin",
                    host="ares1-my24340022.test",
                    port_count=8,
                ),
            },
        )
        calls: list[str] = []
        monkeypatch.setattr(
            ixos_cli, "check_lldp_peer_info", lambda host, _c: (calls.append(host), True)[1]
        )
        results = ixos_cli.precheck_inventory_chassis(inv, {"ares-admin": _cred()})
        assert len(results) == 1
        assert calls == ["ares1-my24340022.test"]

    def test_group_with_defaulted_credentials(self, monkeypatch):
        # When the group omits `credentials`, fall back to inventory.defaults.
        inv = PhysicalInventory(
            name="lab",
            defaults=InventoryDefaults(kind="sonic", credentials="ares-admin"),
            nodes={
                "leaf-a": InventoryNode(role=NodeRole.LEAF, host="leaf-a.test"),
            },
            node_groups={
                "aresone1": InventoryNodeGroup(
                    role=NodeRole.HOST,
                    kind="ixos",
                    host="ares1-my24340022.test",
                    port_count=8,
                ),
            },
        )
        monkeypatch.setattr(ixos_cli, "check_lldp_peer_info", lambda *_: True)
        results = ixos_cli.precheck_inventory_chassis(inv, {"ares-admin": _cred()})
        assert len(results) == 1
        assert results[0].cred_ref == "ares-admin"
