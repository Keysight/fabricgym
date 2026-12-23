"""`resolve_choices`: every choice source's current values, resolved live."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from fabricgym._application.fabric_defaults import EMULATOR_NOS
from fabricgym._application.lab_choices import SOURCES, resolve_choices
from fabricgym._cli._installation_description import CHOICE_SOURCES
from tests.fabric_paths_helpers import pin, pinned_paths

pytestmark = pytest.mark.unit


@pytest.fixture
def lab(monkeypatch, tmp_path: Path) -> Path:
    """A lab root with fabric/ beside a library whose platform and profile files are shipped."""
    library = tmp_path / "ws" / "fabric"
    (library / "platforms").mkdir(parents=True)
    (library / "profiles").mkdir()
    for name in ("containerlab", "physical"):
        (library / "platforms" / f"{name}.yaml").write_text("{}")
    (library / "profiles" / "base.yaml").write_text("{}")
    (library / "profiles" / "mine.yaml").write_text("{}")
    lab_root = tmp_path / "lab1"
    (lab_root / "fabric" / "profiles").mkdir(parents=True)
    (lab_root / "fabric" / "profiles" / "leaf.yaml").write_text("{}")
    pin(monkeypatch, pinned_paths(library, lab_root / "fabric"))
    monkeypatch.setattr(
        "fabricgym._application.lab_choices._shipped_paths",
        lambda workspace: {
            "fabric/platforms/containerlab.yaml",
            "fabric/platforms/physical.yaml",
            "fabric/profiles/base.yaml",
        },
    )
    return lab_root


def _values(doc, source):
    return [c["value"] for c in doc["sources"][source]]


def test_every_named_source_is_present(lab):
    doc = resolve_choices(lab, file_kinds=["profile"])
    assert doc["format"] == 1
    assert set(doc["sources"]) == CHOICE_SOURCES - {"entries:credentials"} | {"files:profile"}
    assert SOURCES | {"entries:credentials"} == CHOICE_SOURCES


def test_platforms_and_nos_listed(lab):
    doc = resolve_choices(lab, file_kinds=[])
    assert _values(doc, "platforms") == ["containerlab", "physical"]
    assert {c["origin"] for c in doc["sources"]["platforms"]} == {"shipped"}
    nos = _values(doc, "nos")
    assert {"linux", "sonic"} <= set(nos)
    assert nos == sorted(nos)
    assert "templates" in doc["sources"] and _values(doc, "templates")
    assert "workloads" in doc["sources"] and _values(doc, "workloads")


def test_nos_kinds_and_nos_names_are_two_sources(lab):
    """Profile `kind` takes a device kind; a spec's `nos` takes a NOS name or alias."""
    doc = resolve_choices(lab, file_kinds=[])
    kinds, names = set(_values(doc, "nos-kinds")), set(_values(doc, "nos"))
    assert "ixos" in kinds and "keysight-aresone" not in kinds
    assert "keysight-aresone" in names and "ixos" not in names
    assert {"sonic", "sonic-vm", "linux"} <= kinds & names


def _only_entry_points(monkeypatch, **groups):
    monkeypatch.setattr(
        "importlib.metadata.entry_points", lambda *, group: list(groups.get(group, []))
    )
    for module in ("fabricgym._infrastructure.fabric.nos_registry",):
        monkeypatch.setattr(f"{module}.registration_allowed", lambda *a, **k: True)


def test_chassis_kinds_are_the_registered_emulator_nos(lab, monkeypatch):
    from fabricgym._infrastructure.fabric.nos_registry import NosDefinition

    # Nothing registered provides an emulator NOS: none is offered, so no chassis shape either.
    other = NosDefinition(vendor="acme", name="acmeos", kind="acmeos")
    dist = SimpleNamespace(name="acme-plugin")
    ep = lambda defn: SimpleNamespace(name=defn.name, dist=dist, load=lambda: defn)  # noqa: E731
    _only_entry_points(monkeypatch, **{"fabricgym.nos": [ep(other)]})
    doc = resolve_choices(lab, file_kinds=[])
    assert _values(doc, "chassis-kinds") == []
    assert not [s for s in doc["sources"]["shapes"] if s["endpoints"] in EMULATOR_NOS]

    # A registered NOS that names an emulator token is listed, with its own origin.
    emulator = NosDefinition(
        vendor="acme", name="chassis", kind="chassis", nos_names=frozenset(EMULATOR_NOS)
    )
    _only_entry_points(monkeypatch, **{"fabricgym.nos": [ep(other), ep(emulator)]})
    doc = resolve_choices(lab, file_kinds=[])
    assert {c["value"]: c["origin"] for c in doc["sources"]["chassis-kinds"]} == dict.fromkeys(
        EMULATOR_NOS, "plugin:acme-plugin"
    )
    assert [s for s in doc["sources"]["shapes"] if s["endpoints"] in EMULATOR_NOS]


def test_core_provides_the_emulator_nos_as_shipped(lab):
    doc = resolve_choices(lab, file_kinds=[])
    assert {c["value"]: c["origin"] for c in doc["sources"]["chassis-kinds"]} == dict.fromkeys(
        EMULATOR_NOS, "shipped"
    )


def test_credential_methods_are_the_store_kinds_with_their_words(lab):
    """A credential entry's `method` takes one of core's credential kinds: listed, shipped,
    each with the first line of its model's description."""
    doc = resolve_choices(lab, file_kinds=[])
    rows = {c["value"]: c for c in doc["sources"]["credential-methods"]}
    assert list(rows) == [
        "gnmi_mtls",
        "password",
        "ssh_agent",
        "ssh_key",
    ]  # sorted, as every source
    assert {c["origin"] for c in rows.values()} == {"shipped"}
    assert rows["ssh_key"]["description"] == "Username + private-key-file SSH credential."


def test_shapes_carry_their_fields(lab):
    doc = resolve_choices(lab, file_kinds=[])
    by_id = {c["value"]: c for c in doc["sources"]["shapes"]}
    shape = by_id["containerlab+linux-host"]
    assert shape["platform"] == "containerlab"
    assert shape["endpoints"] == "linux-host"
    assert shape["scaffold"] == ["--where", "containerlab", "--endpoints", "linux-host"]
    assert shape["description"] == shape["words"]


def test_shapes_name_the_installed_workloads_that_fit_them(lab):
    """Every shape is offered; each says which installed workloads drive its endpoints."""
    doc = resolve_choices(lab, file_kinds=[])
    by_id = {c["value"]: c for c in doc["sources"]["shapes"]}
    assert all(isinstance(row["workloads"], list) for row in by_id.values())
    assert "fabricgym.traffic" in by_id["containerlab+linux-host"]["workloads"]
    chassis = [r for r in by_id.values() if r["endpoints"] in EMULATOR_NOS]
    assert chassis and all("fabricgym.traffic" not in r["workloads"] for r in chassis)
    assert all(r["workloads"] == sorted(r["workloads"]) for r in by_id.values())


def test_profile_files_from_lab_and_workspace(lab):
    doc = resolve_choices(lab, file_kinds=["profile"])
    origins = {c["value"]: c["origin"] for c in doc["sources"]["files:profile"]}
    assert origins == {"base": "shipped", "leaf": "lab", "mine": "workspace"}


def test_credential_entries_per_store(lab):
    creds = lab / "fabric" / "credentials"
    creds.mkdir()
    (creds / "main.yaml").write_text(
        yaml.safe_dump(
            {
                "credentials": {
                    "sw1": {"method": "password", "username": "admin", "password": "hunter2"},
                    "sw0": {"method": "password", "username": "admin", "password": "hunter2"},
                }
            }
        )
    )
    (creds / "broken.yaml").write_text(": not yaml [")
    doc = resolve_choices(lab, file_kinds=[])
    entries = doc["entries"]["credentials"]
    assert [c["value"] for c in entries["main"]] == ["sw0", "sw1"]
    assert entries["broken"] == []
    assert "hunter2" not in json.dumps(doc)


def test_plugin_installed_after_setup_appears(lab, monkeypatch):
    from fabricgym._domain.workloads.registry import WorkloadDefinition
    from fabricgym._infrastructure.fabric.nos_registry import NosDefinition

    nos_defn = NosDefinition(vendor="acme", name="acmeos", kind="acmeos")
    wl_defn = WorkloadDefinition.__new__(WorkloadDefinition)
    wl_defn.__dict__.update(
        vendor="acme",
        name="blast",
        description="Blasts",
        provides=[],
        params=[],
        telemetry=[],
    )

    def fake_eps(*, group):
        dist = SimpleNamespace(name="acme-plugin")
        loads = {
            "fabricgym.nos": nos_defn,
            "fabricgym.workloads": wl_defn,
        }
        if group not in loads:
            return []
        return [SimpleNamespace(name="acme", dist=dist, load=lambda g=group: loads[g])]

    monkeypatch.setattr("importlib.metadata.entry_points", fake_eps)
    monkeypatch.setattr(
        "fabricgym._utils.plugin_namespaces.registration_allowed", lambda *a, **k: True
    )
    monkeypatch.setattr(
        "fabricgym._infrastructure.fabric.nos_registry.registration_allowed",
        lambda *a, **k: True,
    )
    monkeypatch.setattr(
        "fabricgym._domain.workloads.registry.registration_allowed", lambda *a, **k: True
    )
    doc = resolve_choices(lab, file_kinds=[])
    nos = {c["value"]: c["origin"] for c in doc["sources"]["nos"]}
    assert nos["acmeos"] == "plugin:acme-plugin"
    kinds = {c["value"]: c["origin"] for c in doc["sources"]["nos-kinds"]}
    assert kinds["acmeos"] == "plugin:acme-plugin"
    workloads = {c["value"]: c for c in doc["sources"]["workloads"]}
    assert workloads["blast"]["origin"] == "plugin:acme-plugin"
    assert workloads["blast"]["description"] == "Blasts"


def test_json_is_stable(lab):
    a = json.dumps(resolve_choices(lab, file_kinds=["profile"]), sort_keys=True)
    b = json.dumps(resolve_choices(lab, file_kinds=["profile"]), sort_keys=True)
    assert a == b
    doc = resolve_choices(lab, file_kinds=["profile"])
    for name, rows in doc["sources"].items():
        keys = [c["rank"] if name == "shapes" else c["value"] for c in rows]
        assert keys == sorted(keys)
    assert list(doc["sources"]) == sorted(doc["sources"])


def test_chassis_shapes_list_workloads_that_drive_any_traffic_generator(lab, monkeypatch):
    from fabricgym._domain.workloads.registry import WorkloadDefinition, WorkloadRegistry
    from fabricgym.workloads import TRAFFIC_GENERATOR, Drive

    anygen = WorkloadDefinition(
        vendor="acme",
        name="anygen",
        description="Drives any traffic generator.",
        provides=[],
        params=[],
        runner_factory=lambda ctx: None,  # type: ignore[arg-type,return-value]
        drives=(Drive(TRAFFIC_GENERATOR),),
    )
    real = WorkloadRegistry.discover_plugins

    def discover(self, *a, **k):
        real(self, *a, **k)
        self.register(anygen)

    monkeypatch.setattr(WorkloadRegistry, "discover_plugins", discover)
    doc = resolve_choices(lab, file_kinds=[])
    rows = doc["sources"]["shapes"]
    chassis = [r for r in rows if r["endpoints"] in EMULATOR_NOS]
    assert chassis and all("acme.anygen" in r["workloads"] for r in chassis)
    assert all(
        "acme.anygen" not in r["workloads"] for r in rows if r["endpoints"] not in EMULATOR_NOS
    )


def test_shape_rows_carry_the_recipe_and_sort_by_rank(lab):
    rows = resolve_choices(lab, file_kinds=[])["sources"]["shapes"]
    assert rows[0]["value"] == "containerlab+linux-host" and rows[0]["recommended"] is True
    assert [r["rank"] for r in rows] == sorted(r["rank"] for r in rows)
    clab = rows[0]
    assert clab["creates"] == ["spec"] and clab["fill_in"] == []
    assert {"workload": "fabricgym.traffic", "needs": []} in clab["first_tests"]
    assert all(
        {"title", "blurb", "featured", "creates", "fill_in", "first_tests"} <= r.keys()
        for r in rows
    )
