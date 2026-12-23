import pytest
from pydantic import ValidationError

from fabricgym._domain.fabric.profile import DeviceProfile, InterfaceNaming


class TestInterfaceNaming:
    def test_simple_string_pattern(self):
        naming = InterfaceNaming(format="eth{n}")
        assert naming.resolve(1) == "eth1"
        assert naming.resolve(3) == "eth3"

    def test_stride_pattern(self):
        naming = InterfaceNaming(format="Ethernet{n}", start=0, stride=4)
        assert naming.resolve(1) == "Ethernet0"
        assert naming.resolve(2) == "Ethernet4"
        assert naming.resolve(3) == "Ethernet8"

    def test_slot_pattern(self):
        naming = InterfaceNaming(format="e{slot}-{n}", start=1, stride=1)
        assert naming.resolve(1, slot=1) == "e1-1"
        assert naming.resolve(2, slot=1) == "e1-2"

    def test_from_string_shorthand(self):
        naming = InterfaceNaming.from_shorthand("eth{n}")
        assert naming.resolve(1) == "eth1"

    def test_from_dict(self):
        naming = InterfaceNaming.model_validate({"format": "Ethernet{n}", "start": 0, "stride": 4})
        assert naming.resolve(2) == "Ethernet4"


class TestDeviceProfile:
    def test_load_basic_profile(self):
        profile = DeviceProfile(
            name="sonic-leaf",
            kind="sonic",
            nos_version="202305",
            nos_interface_naming=InterfaceNaming(format="eth{n}"),
            defaults={"mtu": 9000},
            fabric_link_config=["ip addr add {ip}/{prefix_len} dev {interface}"],
            host_link_config=["ip addr add {ip}/{prefix_len} dev {interface}"],
            global_config=["sysctl -w net.ipv4.ip_forward=1"],
        )
        assert profile.name == "sonic-leaf"
        assert profile.kind == "sonic"
        assert profile.defaults["mtu"] == 9000

    def test_profile_with_startup_config(self):
        profile = DeviceProfile(
            name="srlinux-leaf",
            kind="srlinux",
            nos_version="24.3.1",
            nos_interface_naming=InterfaceNaming(format="e{slot}-{n}", start=1, stride=1),
            defaults={"mtu": 9000, "slot": 1},
            startup_config="set / interface {interface} subinterface 0 ipv4 address {ip}/{prefix_len}",
        )
        assert profile.startup_config is not None

    def test_profile_from_yaml_dict(self):
        data = {
            "name": "linux-netshoot",
            "kind": "linux",
            "nos_version": "latest",
            "nos_interface_naming": "eth{n}",
            "defaults": {"mtu": 1500},
            "fabric_link_config": [],
            "host_link_config": ["ip addr add {ip}/{prefix_len} dev {interface}"],
            "global_config": [],
        }
        profile = DeviceProfile.model_validate(data)
        assert profile.name == "linux-netshoot"
        assert profile.nos_interface_naming.resolve(1) == "eth1"


class TestProfileFieldRename:
    def test_old_interface_naming_key_rejected_with_migration_error(self):
        data = {
            "name": "sonic-spine-frr",
            "kind": "sonic",
            "nos_version": "202012",
            "interface_naming": {"format": "Ethernet{n}", "start": 0, "stride": 4},
        }
        with pytest.raises(ValidationError) as excinfo:
            DeviceProfile.model_validate(data)
        errors = excinfo.value.errors()
        assert len(errors) == 1
        assert "interface_naming" in errors[0]["msg"]
        assert "nos_interface_naming" in errors[0]["msg"]

    def test_both_old_and_new_keys_rejected(self):
        """Supplying both keys is a migration mistake — must be rejected, not silently accepted."""
        data = {
            "name": "sonic-spine-frr",
            "kind": "sonic",
            "nos_version": "202012",
            "interface_naming": {"format": "Ethernet{n}", "start": 0, "stride": 4},
            "nos_interface_naming": {"format": "Ethernet{n}", "start": 0, "stride": 4},
        }
        with pytest.raises(ValidationError) as excinfo:
            DeviceProfile.model_validate(data)
        errors = excinfo.value.errors()
        assert len(errors) == 1
        assert "interface_naming" in errors[0]["msg"]

    def test_new_nos_interface_naming_key_accepted(self):
        data = {
            "name": "sonic-spine-frr",
            "kind": "sonic",
            "nos_version": "202012",
            "nos_interface_naming": {"format": "Ethernet{n}", "start": 0, "stride": 4},
        }
        profile = DeviceProfile.model_validate(data)
        assert profile.nos_interface_naming.resolve(2) == "Ethernet4"


def test_profile_carries_l1_speed_mode_default():
    profile = DeviceProfile(
        name="keysight-aresone-host",
        kind="ixos",
        nos_version="26.1.0",
        nos_interface_naming="{n}",
        l1_speed_mode="100g_pam4_rs_fec",
    )
    assert profile.l1_speed_mode == "100g_pam4_rs_fec"


def test_profile_l1_speed_mode_optional():
    profile = DeviceProfile(
        name="x",
        kind="linux",
        nos_version="latest",
        nos_interface_naming="eth{n}",
    )
    assert profile.l1_speed_mode is None


@pytest.mark.parametrize("name", ["sonic-leaf-frr", "sonic-spine-frr"])
def test_sonic_frr_profiles_bring_each_configured_interface_up(name):
    """docker-sonic-vs leaves front-panel ports admin-down with no admin_status
    in CONFIG_DB, so every interface the profile addresses is also started."""
    from pathlib import Path

    import yaml

    path = Path(__file__).resolve().parents[4] / "fabric" / "profiles" / f"{name}.yaml"
    profile = DeviceProfile.model_validate(yaml.safe_load(path.read_text()))
    lists = [profile.fabric_link_config, profile.host_link_config]
    for commands in (c for c in lists if c):
        assert "config interface startup {interface}" in commands, name


def test_sonic_profiles_name_the_published_docker_sonic_vs_build():
    """On containerlab a profile's nos_version is the docker-sonic-vs tag, and
    202505 is the oldest build still published (docs/site/guides/fabric.md)."""
    from pathlib import Path

    import yaml

    profiles = Path(__file__).resolve().parents[4] / "fabric" / "profiles"
    loaded = {p.stem: yaml.safe_load(p.read_text()) for p in profiles.glob("sonic-*.yaml")}
    versions = {name: raw["nos_version"] for name, raw in loaded.items() if raw["kind"] == "sonic"}
    assert versions and set(versions.values()) == {"202505"}, versions
