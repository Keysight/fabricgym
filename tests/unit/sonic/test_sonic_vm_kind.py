"""The `sonic-vm` NOS: SONiC as a VM (vrnetlab) on containerlab, configured
over SSH, with a gNMI server."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from fabricgym._application.fabric_defaults import profile_for
from fabricgym._domain.fabric.platform import PlatformMapping
from fabricgym._domain.fabric.profile import DeviceProfile
from tests.platform_helpers import shipped_platform_data

pytestmark = pytest.mark.unit
REPO = Path(__file__).resolve().parents[3]

# The factory T1 layout the VM boots with: these tables hold addresses,
# neighbours and members that collide with the fabric FabricGym builds.
FACTORY_TABLES = [
    "INTERFACE",
    "BGP_NEIGHBOR",
    "LOOPBACK_INTERFACE",
    "DEVICE_NEIGHBOR",
    "DEVICE_NEIGHBOR_METADATA",
    "BGP_PEER_RANGE",
    "VLAN",
    "VLAN_MEMBER",
    "VLAN_INTERFACE",
    "PORTCHANNEL",
    "PORTCHANNEL_MEMBER",
    "PORTCHANNEL_INTERFACE",
    "ACL_TABLE",
    "ACL_RULE",
]


@pytest.mark.parametrize("role", ["spine", "leaf"])
def test_frr_routing_picks_the_sonic_vm_profiles(role):
    name = profile_for("sonic-vm", role, ["frr-bgp"])
    assert name == f"sonic-vm-{role}-frr"
    profile = DeviceProfile.model_validate(
        yaml.safe_load((REPO / "fabric" / "profiles" / f"{name}.yaml").read_text())
    )
    assert profile.kind == "sonic-vm"
    assert profile.nos_version == "202511"
    assert profile.routing == ["frr-bgp"]
    assert profile.nos_interface_naming.resolve(2) == "Ethernet4"
    assert "config interface startup {interface}" in profile.fabric_link_config


def test_containerlab_runs_sonic_vm_as_a_vrnetlab_vm_configured_over_ssh():
    raw = shipped_platform_data("containerlab")
    vm = PlatformMapping.model_validate(raw).kind_mappings["sonic-vm"]
    assert vm.clab_kind == "sonic-vm" and vm.config_method == "ssh"
    assert vm.resolve_image("202511") == "vrnetlab/sonic_sonic-vs:202511"
    assert vm.endpoint_format == "eth{index}"
    assert vm.ssh is not None
    assert (vm.ssh.username, vm.ssh.password, vm.ssh.sudo) == ("admin", "admin", True)
    cleanup, reload, wait = vm.ssh.prepare_commands
    for table in FACTORY_TABLES:
        assert f"'{table}'" in cleanup, table
    assert "bgp_asn" in cleanup and "/etc/sonic/config_db.json" in cleanup
    assert "config reload -y" in reload and " -f" not in reload
    assert "Retry later" in reload
    assert "bgp" in wait and "swss" in wait and wait.startswith("timeout ")


def test_the_factory_cleanup_drops_exactly_those_tables():
    """Run the cleanup's Python against a fake config_db to check what it keeps."""
    import json
    import re
    import subprocess
    import sys

    raw = shipped_platform_data("containerlab")
    cleanup = PlatformMapping.model_validate(raw).kind_mappings["sonic-vm"].ssh.prepare_commands[0]
    code = re.fullmatch(r'python3 -c "(.*)"', cleanup, re.S).group(1)
    data = {t: {"x": {}} for t in FACTORY_TABLES}
    data["PORT"] = {"Ethernet0": {"admin_status": "up"}}
    data["DEVICE_METADATA"] = {"localhost": {"bgp_asn": "65100", "hostname": "sonic"}}
    code = code.replace(
        "json.loads(subprocess.check_output(['sonic-cfggen', '-d', '--print-data']))",
        f"json.loads({json.dumps(json.dumps(data))})",
    ).replace("/etc/sonic/config_db.json", "/dev/stdout")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    kept = json.loads(out.stdout)
    assert set(kept) == {"PORT", "DEVICE_METADATA"}
    assert kept["DEVICE_METADATA"]["localhost"] == {"hostname": "sonic"}


def _reload_command(deadline_s: int = 600) -> str:
    raw = shipped_platform_data("containerlab")
    ssh = PlatformMapping.model_validate(raw).kind_mappings["sonic-vm"].ssh
    assert ssh is not None
    reload = ssh.prepare_commands[1]
    assert "600" in reload
    return reload.replace("600", str(deadline_s)).replace("sleep 10", "sleep 0")


def _run_reload(tmp_path, outputs: list[tuple[int, str]], deadline_s: int = 600):
    """Run the reload step with a fake `config` that answers from *outputs*."""
    import os
    import subprocess

    state = tmp_path / "calls"
    state.write_text("0")
    script = tmp_path / "config"
    lines = ["#!/bin/sh", f'n=$(cat "{state}"); echo $((n+1)) > "{state}"']
    for i, (rc, text) in enumerate(outputs):
        lines.append(f'[ "$n" -eq {i} ] && {{ echo "{text}"; exit {rc}; }}')
    lines.append(f'echo "{outputs[-1][1]}"; exit {outputs[-1][0]}')
    script.write_text("\n".join(lines) + "\n")
    script.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    result = subprocess.run(
        ["sh", "-c", _reload_command(deadline_s)], capture_output=True, text=True, env=env
    )
    return result, int(state.read_text())


NOT_READY = "SwSS container is not ready. Retry later or use -f to avoid system checks"


def test_reload_retries_while_sonic_is_not_ready(tmp_path):
    result, calls = _run_reload(tmp_path, [(7, NOT_READY), (7, NOT_READY), (0, "reloaded")])
    assert result.returncode == 0 and calls == 3


def test_reload_stops_at_once_on_any_other_failure(tmp_path):
    result, calls = _run_reload(tmp_path, [(1, "Error: bad config_db")])
    assert result.returncode != 0 and calls == 1
    assert "bad config_db" in result.stderr


def test_reload_gives_up_with_a_clear_message_after_its_deadline(tmp_path):
    result, _ = _run_reload(tmp_path, [(7, NOT_READY)], deadline_s=0)
    assert result.returncode != 0
    assert "not ready for config reload within 0 s" in result.stderr
