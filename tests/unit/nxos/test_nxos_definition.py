"""``fabricgym.nxos``: containerlab NX-OS, a NOS with no driver, shipped from its package."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from fabricgym._config.installation.components import SetupContext, core_component, run_install
from fabricgym._config.installation.payload import nos_shipped_files
from tests.platform_helpers import shipped_platform_data

pytestmark = pytest.mark.unit

# Captured from the tree before the files moved: workspace path to sha256.
EXPECTED: dict[str, str] = {
    "fabric/configs/nxos-bgp.conf.tmpl": "19db6cc0c0c0edb723a2bf2584a0f72c621e5b50e3ec2f0d78e3a9ec59211df1",
    "fabric/configs/nxos-rocev2-qos.conf.tmpl": "eb3452370a37e316c1a45b9f28295c0c5c2e8e38ec60bd16acac4fd9a04e2962",
    "fabric/profiles/nxos-leaf-roce.yaml": "b336a91b6c388d5cd37d910691143c6c0e59b70ce82efbb1af76abdd02ec41fa",
    "fabric/profiles/nxos-spine-roce.yaml": "1aa27198f91bba663fe528df8db6a28688cae0fdb0c88ac9f7f4d890aaca9528",
}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _definition():
    from fabricgym.nxos import NOS_DEFINITION

    return NOS_DEFINITION


def test_the_definition_is_driverless_and_serves_both_kinds() -> None:
    d = _definition()
    assert (d.vendor, d.name, d.kind) == ("fabricgym", "nxos", "nxos-9300v")
    assert d.aliases == frozenset({"nxos-9500v"})
    assert d.driver is None and d.telemetry is None


def test_kind_mappings_are_for_containerlab_only() -> None:
    d = _definition()
    assert set(d.kind_mappings) == {"containerlab"}
    assert set(d.kind_mappings["containerlab"]) == {"nxos-9300v", "nxos-9500v"}


def test_the_shipped_platform_file_no_longer_carries_nxos_but_the_merged_data_does() -> None:
    import yaml

    raw = yaml.safe_load(
        (Path(__file__).resolve().parents[3] / "fabric/platforms/containerlab.yaml").read_text()
    )
    assert not {"nxos-9300v", "nxos-9500v"} & set(raw["kind_mappings"])
    merged = shipped_platform_data("containerlab")["kind_mappings"]
    assert merged["nxos-9300v"]["image_template"] == "vrnetlab/cisco_n9kv:9300-lite.{nos_version}"
    assert merged["nxos-9500v"]["image_template"] == "vrnetlab/cisco_n9kv:9500-lite.{nos_version}"


def test_the_package_ships_exactly_the_four_files_with_identical_bytes() -> None:
    shipped = _definition().shipped_files
    assert shipped is not None
    files = shipped()
    assert {rel: _sha(p) for rel, p in files.items()} == EXPECTED
    assert all("fabricgym/nxos/data/" in p.as_posix() for p in files.values())
    assert set(EXPECTED) <= set(nos_shipped_files())


def test_setup_lands_the_files_at_their_old_workspace_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FABRICGYM_BOOTSTRAP_DIR", str(tmp_path / "bootstrap"))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    run_install(core_component(), SetupContext("fabricgym", tmp_path / "bootstrap", workspace))
    assert {rel: _sha(workspace / rel) for rel in EXPECTED} == EXPECTED


def test_the_nxos_example_builds_to_the_golden_bound_file() -> None:
    """The golden (containerlab-nxos-roce.bound.yaml) is compared by the fabric
    golden suite; here the example builds with the plugin's mapping."""
    from fabricgym._application.fabric_resolver import resolve_spec
    from fabricgym._domain.fabric.site import LOCAL_SITE

    root = Path(__file__).resolve().parents[3] / "fabric"
    rs = resolve_spec(
        root / "examples" / "containerlab-nxos-roce.yaml", site=LOCAL_SITE, read_dirs=[root]
    )
    assert rs.platform_mapping.kind_mappings["nxos-9300v"].clab_kind == "cisco_n9kv"
