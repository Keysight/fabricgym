"""Kind mappings declare the telemetry sources that cover their nodes."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from fabricgym._application.fabric_resolver import load_platform_mapping
from fabricgym._domain.fabric.platform import KindMapping
from fabricgym._infrastructure.fabric.nos.ixos import IXOS_DEFINITION
from fabricgym._infrastructure.fabric.nos_registry import package_kind_mappings

REPO_FABRIC = Path(__file__).resolve().parents[4] / "fabric"


def test_telemetry_is_required():
    with pytest.raises(ValidationError, match="telemetry"):
        KindMapping(config_method="exec")  # type: ignore[call-arg]


def test_empty_list_is_refused_none_is_spelled():
    with pytest.raises(ValidationError, match="none"):
        KindMapping(config_method="exec", telemetry=[])


def test_none_means_no_sources():
    assert KindMapping(config_method="exec", telemetry="none").telemetry_sources() == []
    assert KindMapping(config_method="exec", telemetry=["netdev"]).telemetry_sources() == ["netdev"]


@pytest.mark.parametrize(
    ("package", "deployer", "kind", "expected"),
    [
        ("fabricgym.sonic", "containerlab", "sonic", ["netdev"]),
        ("fabricgym.sonic", "containerlab", "sonic-vm", ["gnmi"]),
        ("fabricgym.sonic", "physical", "sonic", ["gnmi"]),
        ("fabricgym.nxos", "containerlab", "nxos-9300v", []),
        ("fabricgym.nxos", "containerlab", "nxos-9500v", []),
    ],
)
def test_shipped_plugin_declarations(package, deployer, kind, expected):
    entry = package_kind_mappings(package)[deployer][kind]
    assert KindMapping.model_validate(entry).telemetry_sources() == expected


def test_ixos_is_declared_unmonitored():
    entry = IXOS_DEFINITION.kind_mappings["physical"]["ixos"]
    assert KindMapping.model_validate(entry).telemetry_sources() == []


@pytest.mark.parametrize(
    ("platform", "expected"),
    [("containerlab", ["netdev"]), ("physical", []), ("physical-l2", []), ("nic-host", [])],
)
def test_shipped_platform_linux_declarations(platform, expected):
    mapping = load_platform_mapping(platform, [REPO_FABRIC])
    assert mapping.kind_mappings["linux"].telemetry_sources() == expected


def test_a_platform_file_entry_missing_telemetry_names_kind_and_file(tmp_path):
    raw = yaml.safe_load((REPO_FABRIC / "platforms" / "physical.yaml").read_text())
    raw["kind_mappings"]["linux"] = {"config_method": "ssh"}
    (tmp_path / "platforms").mkdir()
    path = tmp_path / "platforms" / "physical.yaml"
    path.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValueError, match=r"kind_mappings\.linux\.telemetry") as exc:
        load_platform_mapping("physical", [tmp_path])
    assert str(path) in str(exc.value)
    assert "kind 'linux' on platform 'physical', from the platform file" in str(exc.value)


def test_a_plugin_entry_missing_telemetry_names_kind_platform_and_plugin(monkeypatch):
    from fabricgym._infrastructure.fabric import nos_registry

    registry = nos_registry.default_nos_registry()
    defn = next(d for d in registry.definitions() if d.name == "sonic")
    broken = {"physical": {"sonic": {"config_method": "ssh"}}}
    monkeypatch.setattr(defn, "kind_mappings", broken)
    with pytest.raises(ValueError) as exc:
        load_platform_mapping("physical", [REPO_FABRIC])
    message = str(exc.value)
    assert "kind_mappings.sonic.telemetry" in message
    assert "kind 'sonic' on platform 'physical', from NOS plugin fabricgym.sonic" in message
