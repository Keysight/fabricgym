"""Core deploys, checks drift on, attests and destroys a fabric of a NOS it
has never heard of, with no ``fabricgym.sonic`` loaded (spec §9).

The scenario runs in a subprocess (`scenario.py`) so the module table starts
clean: the registry there holds only ``fakenos`` and ``linux``, patched in
before any deploy code is imported, so the ``sonic`` entry point is never
loaded.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_REPO = Path(__file__).resolve().parents[3]


# Calls the driver records without a node (it is not told one) count for every node.
def _subsequence(wanted: list[str], calls: list[str]) -> bool:
    """True when `wanted` occurs in `calls` in order (not necessarily adjacent)."""
    it = iter(calls)
    return all(any(c == w for c in it) for w in wanted)


@pytest.fixture(scope="module")
def result(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    out = tmp_path_factory.mktemp("fakenos") / "result.json"
    env = {k: v for k, v in os.environ.items() if k != "FORCE_COLOR"}
    proc = subprocess.run(
        [sys.executable, "-m", "tests.unit.fakenos.scenario", str(out)],
        cwd=_REPO,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    loaded: dict[str, Any] = json.loads(out.read_text())
    return loaded


@pytest.mark.unit
class TestNoSonic:
    def test_registry_holds_only_the_fake_and_linux(self, result: dict[str, Any]) -> None:
        assert result["registry"] == ["fabricgym.fakenos", "fabricgym.linux"]

    def test_sonic_package_never_imported(self, result: dict[str, Any]) -> None:
        assert result["sonic_modules"] == []


@pytest.mark.unit
class TestPermissiveBundledPair:
    """Two fakenos leaves joined by two links: permissive, one bundle each."""

    def test_deploy_drives_the_driver(self, result: dict[str, Any]) -> None:
        calls = result["permissive"]["deploy_calls"]["leaf1"]
        assert _subsequence(
            [
                "open_session",
                "discover_hostname",
                "discover_peer_topology",
                "discover_port_aliases",
                "detect_version",
                "bundle_name",
                "fetch_config_snapshot",
                "discover_desired_scope",
                "qos_overlay",
                "render_replace_config",
                "plan_merge_commands",
                "apply_plan",
                "fetch_config_snapshot",
                "attest_owned",
                "bundle_problems",
            ],
            calls,
        ), calls
        assert "apply_replace" not in calls  # permissive never replaces

    def test_deploy_lands_the_bundle_and_vlan(self, result: dict[str, Any]) -> None:
        # Members take the bundle's MTU before they join.
        assert result["permissive"]["after_deploy"]["leaf1"] == {
            "bundle": {"bond1": '{"mtu": "9100", "admin_status": "up"}'},
            "bundle_member": {"bond1|eth1": "present", "bond1|eth2": "present"},
            "interface_mtu": {"eth1": "9100", "eth2": "9100"},
            "vlan": {"3": "present"},
            "vlan_member": {"3|bond1": "untagged"},
        }

    def test_plan_commands_reach_the_session(self, result: dict[str, Any]) -> None:
        batches = result["permissive"]["batches"]["leaf1"]
        assert "fake create vlan 3 present" in batches[0]

    def test_deploy_records_attestation_and_ops(self, result: dict[str, Any]) -> None:
        stash = result["permissive"]["stash"]
        assert stash["convergence_policies"] == {"leaf1": "permissive", "leaf2": "permissive"}
        assert stash["attestations"]["leaf1"]["scope"] == "owned"
        assert stash["attestations"]["leaf1"]["diff_lines"] == []
        tables = sorted({op["table"] for op in stash["applied_ops"]["leaf1"]})
        assert tables == ["bundle", "bundle_member", "interface_mtu", "vlan", "vlan_member"]

    def test_drift(self, result: dict[str, Any]) -> None:
        drift = result["permissive"]["drift"]
        assert drift["hostnames"] == {"leaf1": "leaf1", "leaf2": "leaf2"}
        assert drift["clean"] == []
        assert drift["dirty"] == ["leaf1: vlan_member 3|bond1 live=absent desired=untagged"]

    def test_destroy_restores_and_round_trips(self, result: dict[str, Any]) -> None:
        permissive = result["permissive"]
        assert permissive["after_destroy"] == permissive["before_deploy"]
        calls = permissive["destroy_calls"]["leaf1"]
        assert _subsequence(
            [
                "generate_teardown_commands",
                "plan_batches",
                "discover_hostname",
                "apply_plan",
                "fetch_config_snapshot",
                "scoped_diff",
            ],
            calls,
        ), calls
        assert permissive["destroyed"] is True


@pytest.mark.unit
class TestStrictNode:
    """One strict fakenos leaf with another operator's VLAN 100 on it."""

    def test_deploy_falls_back_to_replace_when_attestation_fails(
        self, result: dict[str, Any]
    ) -> None:
        # The device drops the VLAN membership on apply, so the whole-file
        # attestation fails and core replaces the config with the target.
        calls = result["strict"]["deploy_calls"]["leaf1"]
        assert _subsequence(
            [
                "fetch_config_snapshot",
                "render_replace_config",
                "plan_merge_commands",
                "apply_plan",
                "fetch_config_snapshot",
                "apply_replace",
                "discover_interfaces",
                "counters_present",
                "fetch_config_snapshot",
            ],
            calls,
        ), calls
        assert "attest_owned" not in calls  # strict attests the whole file

    def test_deploy_converges_on_the_target(self, result: dict[str, Any]) -> None:
        strict = result["strict"]
        assert strict["after_deploy"] == {
            "vlan": {"100": "present", "3": "present"},
            "vlan_member": {"3|eth1": "untagged"},
        }
        attestation = strict["stash"]["attestations"]["leaf1"]
        assert attestation["scope"] == "full"
        assert attestation["diff_lines"] == []

    def test_strict_drift_sees_out_of_scope_change(self, result: dict[str, Any]) -> None:
        drift = result["strict"]["drift"]
        assert drift["clean"] == []
        assert drift["dirty"] == ["leaf1: vlan|200: live='present' intended=None"]

    def test_destroy_reloads_baseline_after_failed_attestation(
        self, result: dict[str, Any]
    ) -> None:
        strict = result["strict"]
        calls = strict["destroy_calls"]["leaf1"]
        assert _subsequence(
            [
                "generate_teardown_commands",
                "plan_batches",
                "discover_hostname",
                "apply_plan",
                "fetch_config_snapshot",
                "apply_replace",
                "discover_interfaces",
            ],
            calls,
        ), calls
        assert strict["after_destroy"] == {"vlan": {"100": "present"}}
        assert strict["destroyed"] is True
