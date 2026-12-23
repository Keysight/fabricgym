"""A platform's kind mappings: the NOS definitions' entries, overlaid by the
platform file's own (the file wins). A kind no NOS plugin serves, or a
driver-less kind on a platform that configures nodes through a driver, fails
at build (spec §4.2)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from fabricgym._application.fabric_resolver import load_platform_mapping, resolve_spec
from fabricgym._domain.fabric.platform import KindMapping
from fabricgym._domain.fabric.site import LOCAL_SITE, SiteSpec

_FABRIC_ROOT = Path(__file__).resolve().parents[3] / "fabric"

# The entries the shipped platform files carried before the SONiC package
# took them over, verbatim, plus the `image_source` added since (no registry
# publishes either image).
_CLAB_SONIC: dict[str, Any] = {
    "image_template": "docker-sonic-vs:{nos_version}",
    "image_source": (
        "Load it once from SONiC's build server (the image is built for amd64 only):\n"
        "  curl -L -o docker-sonic-vs.gz 'https://sonic-build.azurewebsites.net/api/sonic/"
        "artifacts?branchName={nos_version}&platform=vs&target=target/docker-sonic-vs.gz'\n"
        "  docker load -i docker-sonic-vs.gz\n"
        "  docker tag docker-sonic-vs:latest {image}"
    ),
    "config_method": "exec",
    "telemetry": ["netdev"],
    "clab_kind": "linux",
    "boot_delay": 60,
    "endpoint_format": "eth{index}",
    "boot_commands": ["sh -c 'mkdir -p /etc/sonic && ln -sfn /etc/frr /etc/sonic/frr'"],
    "resources": {"shm_size": "4gb"},
}
_CLAB_SONIC_VM: dict[str, Any] = {
    "image_template": "vrnetlab/sonic_sonic-vs:{nos_version}",
    "image_source": (
        "Build it locally with vrnetlab (https://github.com/srl-labs/vrnetlab) from SONiC's "
        "VM disk image:\n"
        "  curl -L -o sonic-vs.img.gz 'https://sonic-build.azurewebsites.net/api/sonic/"
        "artifacts?branchName={nos_version}&platform=vs&target=target/sonic-vs.img.gz'\n"
        "  gunzip sonic-vs.img.gz\n"
        "then build vrnetlab's sonic directory as its README describes, and check the "
        "result is tagged {image}."
    ),
    "config_method": "ssh",
    "telemetry": ["gnmi"],
    "clab_kind": "sonic-vm",
    "endpoint_format": "eth{index}",
    "ssh": {
        "username": "admin",
        "password": "admin",
        "sudo": True,
        "ready_timeout_s": 900,
        "prepare_commands": [
            'python3 -c "import json, subprocess; d = json.loads(subprocess.check_output('
            "['sonic-cfggen', '-d', '--print-data'])); [d.pop(t, None) for t in ['INTERFACE', "
            "'BGP_NEIGHBOR', 'LOOPBACK_INTERFACE', 'DEVICE_NEIGHBOR', "
            "'DEVICE_NEIGHBOR_METADATA', 'BGP_PEER_RANGE', 'VLAN', 'VLAN_MEMBER', "
            "'VLAN_INTERFACE', 'PORTCHANNEL', 'PORTCHANNEL_MEMBER', 'PORTCHANNEL_INTERFACE', "
            "'ACL_TABLE', 'ACL_RULE']]; d.get('DEVICE_METADATA', {}).get('localhost', {})"
            ".pop('bgp_asn', None); json.dump(d, open('/etc/sonic/config_db.json', 'w'), "
            'indent=4)"',
            "sh -c 'end=$(($(date +%s) + 600)); while :; do out=$(config reload -y 2>&1) && "
            '{ echo "$out"; exit 0; }; case "$out" in *"Retry later"*) ;; *) echo "$out" >&2; '
            'exit 1 ;; esac; if [ "$(date +%s)" -ge "$end" ]; then echo "SONiC was not ready '
            "for config reload within 600 s: $out\" >&2; exit 1; fi; sleep 10; done'",
            'timeout 600 sh -c \'until docker ps --format "{{.Names}}" | grep -qx bgp && '
            'docker ps --format "{{.Names}}" | grep -qx swss; do sleep 5; done\'',
        ],
    },
}
_PHYSICAL_SONIC: dict[str, Any] = {"config_method": "ssh", "telemetry": ["gnmi"]}


@pytest.mark.parametrize(
    ("platform", "kind", "expected"),
    [
        ("containerlab", "sonic", _CLAB_SONIC),
        ("containerlab", "sonic-vm", _CLAB_SONIC_VM),
        ("physical", "sonic", _PHYSICAL_SONIC),
        ("physical-l2", "sonic", _PHYSICAL_SONIC),
    ],
)
def test_shipped_platform_resolves_sonic_to_todays_mapping(platform, kind, expected):
    mapping = load_platform_mapping(platform, [_FABRIC_ROOT])
    assert mapping.kind_mappings[kind] == KindMapping.model_validate(expected)


@pytest.mark.parametrize("platform", ["physical", "physical-l2"])
def test_physical_platforms_get_ixos_from_its_nos_definition(platform):
    """The platform files carry no ixos entry; IxOS's NOS definition supplies
    it, unconfigured and declaring no telemetry."""
    raw = yaml.safe_load((_FABRIC_ROOT / "platforms" / f"{platform}.yaml").read_text())
    assert "ixos" not in raw["kind_mappings"]
    mapping = load_platform_mapping(platform, [_FABRIC_ROOT])
    assert mapping.kind_mappings["ixos"] == KindMapping.model_validate(
        {"config_method": "none", "telemetry": "none"}
    )


@pytest.mark.parametrize("platform", ["containerlab", "physical", "physical-l2"])
def test_shipped_platform_files_no_longer_carry_sonic(platform):
    raw = yaml.safe_load((_FABRIC_ROOT / "platforms" / f"{platform}.yaml").read_text())
    assert not {"sonic", "sonic-vm"} & set(raw["kind_mappings"])


def test_the_sonic_package_owns_the_entries():
    from fabricgym.sonic import NOS_DEFINITION

    assert NOS_DEFINITION.kind_mappings == {
        "containerlab": {"sonic": _CLAB_SONIC, "sonic-vm": _CLAB_SONIC_VM},
        "physical": {"sonic": _PHYSICAL_SONIC},
    }


def _workspace_copy(tmp_path: Path, platform: str, **own: dict[str, Any]) -> Path:
    """A workspace-style fabric dir whose platform file is the user's own copy:
    the shipped file with ``own`` written into its kind_mappings."""
    raw = yaml.safe_load((_FABRIC_ROOT / "platforms" / f"{platform}.yaml").read_text())
    raw["kind_mappings"].update(own)
    root = tmp_path / "fabric"
    (root / "platforms").mkdir(parents=True)
    (root / "platforms" / f"{platform}.yaml").write_text(yaml.safe_dump(raw))
    return root


def test_a_platform_files_own_sonic_entry_wins(tmp_path):
    """Review Focus 3: a user-edited copy that still carries a `sonic` mapping
    keeps working, and its entry wins over the plugin's."""
    mine = {**_CLAB_SONIC, "image_template": "registry.example/my-sonic:{nos_version}"}
    root = _workspace_copy(tmp_path, "containerlab", sonic=mine)
    mapping = load_platform_mapping("containerlab", [root])
    assert mapping.kind_mappings["sonic"].resolve_image("202305") == (
        "registry.example/my-sonic:202305"
    )
    # Kinds the copy does not name still come from the plugin.
    assert mapping.kind_mappings["sonic-vm"] == KindMapping.model_validate(_CLAB_SONIC_VM)


def test_the_files_entry_replaces_the_plugins_whole(tmp_path):
    """The file's entry is taken as written, not merged field by field."""
    root = _workspace_copy(
        tmp_path, "containerlab", sonic={"config_method": "exec", "telemetry": "none"}
    )
    sonic = load_platform_mapping("containerlab", [root]).kind_mappings["sonic"]
    assert sonic == KindMapping.model_validate({"config_method": "exec", "telemetry": "none"})


def _write_spec(tmp_path: Path, roles: dict[str, Any]) -> Path:
    path = tmp_path / "f.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "fabric": "f",
                "topology": "clos",
                "size": {"spines": 1, "leaves": 1, "hosts_per_leaf": 1},
                "roles": roles,
            }
        )
    )
    return path


_UNSERVED = (
    r"^kind 'sonc' is not served by any installed NOS plugin \(installed: "
    r"fabricgym\.ixos, fabricgym\.linux, fabricgym\.nxos, fabricgym\.sonic\)$"
)


def test_an_unserved_nos_fails_at_build_on_containerlab(tmp_path):
    """Review Focus 2: a typo'd `nos:` is refused at build, naming the kind and
    the installed NOS plugins."""
    spec = _write_spec(tmp_path, {"leaf": {"nos": "sonc"}})
    with pytest.raises(ValueError, match=_UNSERVED):
        resolve_spec(spec, site=LOCAL_SITE, read_dirs=[_FABRIC_ROOT])


def test_an_unserved_nos_fails_at_build_on_physical(tmp_path):
    spec = _write_spec(tmp_path, {"spine": {"nos": "sonc"}})
    site = SiteSpec.model_validate(
        {
            "site": "s",
            "where": "physical",
            "inventory": {
                "spines": ["spine-a.example.com"],
                "leaves": ["leaf-a.example.com"],
                "credentials": "c",
            },
        }
    )
    with pytest.raises(ValueError, match=_UNSERVED):
        resolve_spec(spec, site=site, read_dirs=[_FABRIC_ROOT])


def test_a_driverless_kind_on_physical_fails_at_build(tmp_path):
    spec = _write_spec(
        tmp_path,
        {"leaf": {"nos": "nxos-9300v", "version": "10.5.5.M", "presets": ["nxos-bgp"]}},
    )
    site = SiteSpec.model_validate(
        {
            "site": "s",
            "where": "physical",
            "inventory": {
                "spines": ["spine-a.example.com"],
                "leaves": ["leaf-a.example.com"],
                "credentials": "c",
            },
        }
    )
    with pytest.raises(
        ValueError,
        match=(
            r"^kind 'nxos-9300v' has no driver; platform 'physical' configures nodes "
            r"through one$"
        ),
    ):
        resolve_spec(spec, site=site, read_dirs=[_FABRIC_ROOT])


def test_a_driverless_kind_on_containerlab_still_builds():
    """NX-OS on containerlab is configured by its startup config, not a driver."""
    rs = resolve_spec(
        _FABRIC_ROOT / "examples" / "containerlab-nxos-roce.yaml",
        site=LOCAL_SITE,
        read_dirs=[_FABRIC_ROOT],
    )
    assert rs.platform_mapping.kind_mappings["nxos-9300v"].config_method == "startup_config"


def test_the_bound_gate_refuses_a_profile_named_unserved_kind():
    """A kind reached through a named profile (not a `nos:` token) is checked
    on the bound."""
    from fabricgym._application.fabric_resolver import check_kinds_buildable

    mapping = load_platform_mapping("containerlab", [_FABRIC_ROOT])
    with pytest.raises(ValueError, match=_UNSERVED):
        check_kinds_buildable(["linux", "sonc"], mapping)
    check_kinds_buildable(["linux", "sonic", "sonic-vm", "nxos-9300v"], mapping)


def _renamed_copy(tmp_path: Path, platform: str, name: str) -> Path:
    """A lab's copy of a shipped platform file under its own name."""
    raw = yaml.safe_load((_FABRIC_ROOT / "platforms" / f"{platform}.yaml").read_text())
    raw["name"] = name
    root = tmp_path / "fabric"
    (root / "platforms").mkdir(parents=True, exist_ok=True)
    (root / "platforms" / f"{name}.yaml").write_text(yaml.safe_dump(raw))
    return root


def test_a_renamed_containerlab_platform_gets_the_plugins_mappings(tmp_path):
    """Mappings are keyed by deployer: `name:` is only a lab's label."""
    root = _renamed_copy(tmp_path, "containerlab", "my-lab")
    mine = load_platform_mapping("my-lab", [root])
    shipped = load_platform_mapping("containerlab", [_FABRIC_ROOT])
    assert mine.deployer_name == "containerlab"
    for kind in ("sonic", "sonic-vm", "nxos-9300v", "nxos-9500v"):
        assert mine.kind_mappings[kind] == shipped.kind_mappings[kind]
    assert mine.kind_mappings["sonic"] == KindMapping.model_validate(_CLAB_SONIC)
    assert mine.kind_mappings["sonic-vm"] == KindMapping.model_validate(_CLAB_SONIC_VM)


def test_a_renamed_physical_platform_gets_sonics_physical_mapping(tmp_path):
    root = _renamed_copy(tmp_path, "physical", "my-rack")
    mine = load_platform_mapping("my-rack", [root])
    assert mine.deployer_name == "physical"
    assert mine.kind_mappings["sonic"] == KindMapping.model_validate(_PHYSICAL_SONIC)
    assert "sonic-vm" not in mine.kind_mappings


def test_a_platform_without_deployer_takes_the_default_rule(tmp_path):
    """No `deployer:` resolves as `deployer_name` does: `physical-*` names
    use the physical deployer, so they get its mappings."""
    root = _renamed_copy(tmp_path, "physical-l2", "physical-l2-rack")
    path = root / "platforms" / "physical-l2-rack.yaml"
    raw = yaml.safe_load(path.read_text())
    del raw["deployer"]
    path.write_text(yaml.safe_dump(raw))
    mine = load_platform_mapping("physical-l2-rack", [root])
    assert mine.deployer is None and mine.deployer_name == "physical"
    assert mine.kind_mappings["sonic"] == KindMapping.model_validate(_PHYSICAL_SONIC)


class _Node:
    def __init__(self, name: str, kind: str) -> None:
        self.name, self.kind = name, kind


_UNMAPPED = (
    r"^node 'leaf1' \(kind 'sonic'\) has no kind mapping on platform 'bare' "
    r"\(deployer 'containerlab'\)\. NOS plugins contribute mappings by deployer, "
    r"not platform name: install a NOS plugin that maps 'sonic' for deployer "
    r"'containerlab', or add a 'sonic' entry to the platform file's kind_mappings$"
)


def _bare_platform(deployer: str):
    from fabricgym._domain.fabric.platform import PlatformMapping
    from tests.platform_helpers import ROLE_DEFAULTS

    return PlatformMapping.model_validate(
        {
            "name": "bare",
            "deployer": deployer,
            "addressing": {"source": "none"},
            "role_defaults": ROLE_DEFAULTS.model_dump(),
            "kind_mappings": {"linux": {"config_method": "exec", "telemetry": "none"}},
        }
    )


def test_a_kind_with_no_mapping_on_its_platform_fails_at_build():
    """A platform (built in code, so no plugin mapping merges in) that maps
    nothing for `sonic`: the node is refused, not rendered without an image."""
    from fabricgym._infrastructure.fabric.bound_validation import check_kinds_mapped

    with pytest.raises(ValueError, match=_UNMAPPED):
        check_kinds_mapped(
            [_Node("h1", "linux"), _Node("leaf1", "sonic")], _bare_platform("containerlab")
        )


def test_the_shipped_containerlab_platform_maps_every_kind_its_plugins_serve():
    from fabricgym._infrastructure.fabric.bound_validation import check_kinds_mapped

    mapping = load_platform_mapping("containerlab", [_FABRIC_ROOT])
    check_kinds_mapped(
        [_Node(k, k) for k in ("linux", "sonic", "sonic-vm", "nxos-9300v", "nxos-9500v")],
        mapping,
    )


def test_deployers_that_never_read_kind_mappings_are_exempt():
    """The physical deployer configures through the kind's driver and skips a
    chassis (physical-l2.yaml leaves `ixos` unmapped on purpose); nic-host
    reads no kind mappings. Neither refuses an unmapped kind."""
    from fabricgym._infrastructure.fabric.bound_validation import check_kinds_mapped

    check_kinds_mapped(
        [_Node("chassis", "ixos")], load_platform_mapping("physical-l2", [_FABRIC_ROOT])
    )
    check_kinds_mapped([_Node("leaf1", "acme")], _bare_platform("physical"))
    check_kinds_mapped([_Node("leaf1", "sonic")], _bare_platform("nic-host"))
    with pytest.raises(ValueError, match=r"kind 'ixos'.*deployer 'containerlab'"):
        check_kinds_mapped([_Node("chassis", "ixos")], _bare_platform("containerlab"))


def test_an_uninstalled_deployer_is_left_to_the_deployer_registry():
    from fabricgym._infrastructure.fabric.bound_validation import check_kinds_mapped

    check_kinds_mapped([_Node("leaf1", "sonic")], _bare_platform("no-such-deployer"))


def test_containerlab_deploy_backstop_refuses_an_unmapped_kind():
    """A bound that skipped `fabric build` is refused at deploy too."""
    from fabricgym._infrastructure.fabric.containerlab_deployer import NewContainerlabDeployer
    from tests.unit.infrastructure.fabric import test_physical_deploy_modes as modes

    bound = modes._make_bound(kind="sonic").model_copy(update={"platform": "bare"})
    with pytest.raises(ValueError, match=r"^node '\w+' \(kind 'sonic'\) has no kind mapping"):
        NewContainerlabDeployer(_bare_platform("containerlab")).deploy(bound)


def test_a_kind_with_no_mapping_fails_fabric_build(tmp_path, monkeypatch):
    """`fabricgym fabric build` refuses a node whose kind (here a third-party
    `acme` NOS that maps nothing for containerlab) has no mapping on a renamed
    containerlab platform, naming the node, kind, platform and deployer,
    instead of rendering the node with no containerlab kind and no image."""
    from typer.testing import CliRunner

    from fabricgym._cli.fabric import fabric_app
    from fabricgym._infrastructure.fabric import nos_registry
    from fabricgym._infrastructure.fabric.nos_registry import NosDefinition
    from tests.fabric_paths_helpers import pin, pinned_paths
    from tests.unit.infrastructure.fabric.conftest import _AcmeDriver, _registry_with

    reg = _registry_with(
        NosDefinition(vendor="fabricgym", name="acme", kind="acme", driver=_AcmeDriver)
    )
    monkeypatch.setattr(nos_registry, "default_nos_registry", lambda: reg)
    monkeypatch.chdir(tmp_path)
    lab = tmp_path / "lab-a" / "fabric"
    for d in ("specs", "platforms", "profiles", "sites"):
        (lab / d).mkdir(parents=True)
    (lab / "specs" / "lab-p2p.yaml").write_text(
        "fabric: lab-p2p\ntopology: point_to_point\nsize: {hosts: 2}\n"
        "roles:\n  host: {profile: acme-host}\n"
    )
    profile = yaml.safe_load((_FABRIC_ROOT / "profiles" / "netshoot-host.yaml").read_text())
    profile.update(name="acme-host", kind="acme")
    (lab / "profiles" / "acme-host.yaml").write_text(yaml.safe_dump(profile))
    raw = yaml.safe_load((_FABRIC_ROOT / "platforms" / "containerlab.yaml").read_text())
    raw["name"] = "my-lab"
    (lab / "platforms" / "my-lab.yaml").write_text(yaml.safe_dump(raw))
    (lab / "sites" / "s.yaml").write_text("site: s\nwhere: my-lab\n")
    pin(monkeypatch, pinned_paths(_FABRIC_ROOT, lab))
    result = CliRunner().invoke(
        fabric_app, ["build", "lab-p2p", "--site", "s"], env={"COLUMNS": "300"}
    )
    assert result.exit_code == 1, result.output
    flat = " ".join(result.output.split())
    assert (
        "node 'host1' (kind 'acme') has no kind mapping on platform 'my-lab' (deployer "
        "'containerlab'). NOS plugins contribute mappings by deployer, not platform name" in flat
    ), (flat, result.exception)


def test_only_containerlab_realizes_nodes_from_kind_mappings():
    """The refusal is the deployer's own declaration, not a list of names."""
    from fabricgym._infrastructure.fabric.deployers import DEPLOYERS

    assert {n for n, d in DEPLOYERS.items() if d.realizes_nodes_from_kind_mappings} == {
        "containerlab"
    }
