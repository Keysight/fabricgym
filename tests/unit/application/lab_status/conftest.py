"""Fixture labs for `lab_status`, copied to a tmp dir and pinned as the only lab."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from pydantic import BaseModel

from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState
from fabricgym._domain.workloads.registry import WorkloadDefinition, WorkloadRegistry
from fabricgym.workloads import TRAFFIC_GENERATOR, Drive, SiteSettings
from tests.fabric_paths_helpers import pin, pinned_paths, shipped_platforms_library

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "lab_status"


@pytest.fixture
def make_lab(monkeypatch, tmp_path: Path) -> Callable[[str], Path]:
    """Copy fixture lab ``name`` into tmp and configure it beside any made before."""
    library = shipped_platforms_library(tmp_path)
    labs: list[Path] = []

    def _make(name: str) -> Path:
        root = tmp_path / name
        shutil.copytree(FIXTURES / name, root)
        labs.append(root / "fabric")
        pin(monkeypatch, pinned_paths(library, *labs))
        return root

    return _make


def write_deployed(root: Path, label: str, *, state=DeploymentState.DEPLOYED) -> Path:
    """A deployed file for ``bound/<label>.yaml``, carrying that file's content hash."""
    bound = BoundTopology.load_yaml(root / "fabric" / "bound" / f"{label}.yaml")
    deployed = DeployedTopology(
        name=bound.name,
        state=state,
        platform=bound.platform,
        nodes=[],
        links=[],
        bound_source_hash=bound.content_hash(),
        deployed_at="2026-11-24T00:00:00+00:00",
    )
    path = root / "fabric" / "deployed" / f"{label}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    deployed.save_yaml(path)
    return path


def edit_yaml(path: Path, change) -> None:
    data = yaml.safe_load(path.read_text())
    change(data)
    path.write_text(yaml.safe_dump(data, sort_keys=False))


@pytest.fixture
def clab_min(make_lab: Callable[[str], Path]) -> Path:
    return make_lab("clab-min")


@pytest.fixture
def empty_lab(make_lab: Callable[[str], Path]) -> Path:
    return make_lab("empty")


@pytest.fixture
def stray_clab_site(make_lab: Callable[[str], Path]) -> Path:
    return make_lab("stray-clab-site")


@pytest.fixture
def tgen_partial(make_lab: Callable[[str], Path]) -> Path:
    return make_lab("tgen-partial")


@pytest.fixture
def physical_complete(make_lab: Callable[[str], Path]) -> Path:
    root = make_lab("physical-complete")
    write_deployed(root, "lab1@lab1")
    return root


@pytest.fixture
def physical_missing_login(physical_complete: Path) -> Path:
    """The complete lab, but its chassis logs in as a label its store does not have."""

    def _chassis(site):
        site["inventory"]["chassis"] = {
            "kind": "tgen-x",
            "host": "tgen1.example.com",
            "credentials": "tgen-admin",
        }

    edit_yaml(physical_complete / "fabric" / "sites" / "lab1.yaml", _chassis)
    return physical_complete


@pytest.fixture
def two_pipelines_one_deployed(make_lab: Callable[[str], Path]) -> Path:
    """Two specs built on one physical site; only the first one is deployed."""
    root = make_lab("physical-complete")
    fabric = root / "fabric"
    shutil.copy(fabric / "specs" / "lab1.yaml", fabric / "specs" / "lab2.yaml")
    edit_yaml(fabric / "specs" / "lab2.yaml", lambda d: d.update(fabric="lab2"))
    shutil.copy(fabric / "bound" / "lab1@lab1.yaml", fabric / "bound" / "lab2@lab1.yaml")
    edit_yaml(fabric / "bound" / "lab2@lab1.yaml", lambda d: d.update(name="lab2"))
    write_deployed(root, "lab1@lab1")
    return root


class TgenSettings(BaseModel):
    location: str
    speed: str = "100G"


FAKE_TGEN = WorkloadDefinition(
    vendor="acme",
    name="tgen",
    description="A fake traffic-generator workload.",
    provides=[],
    params=[],
    runner_factory=lambda ctx: None,  # type: ignore[arg-type,return-value]
    drives=(Drive("tgen-x"),),
    site_settings=SiteSettings("tgen", TgenSettings),
)


def _registering(monkeypatch, defn: WorkloadDefinition) -> str:
    from fabricgym._application.lab_status import first_test

    real = first_test._registry

    def _registry() -> WorkloadRegistry:
        reg = real()
        reg.register(defn)
        return reg

    monkeypatch.setattr(first_test, "_registry", _registry)
    return defn.qualified_name


ANY_TGEN = WorkloadDefinition(
    vendor="acme",
    name="anytgen",
    description="A workload that drives any traffic generator, on physical-l2 only.",
    provides=[],
    params=[],
    runner_factory=lambda ctx: None,  # type: ignore[arg-type,return-value]
    drives=(Drive(TRAFFIC_GENERATOR, frozenset({"physical-l2"})),),
)


@pytest.fixture
def any_tgen_workload(monkeypatch) -> str:
    """Register a workload that drives any traffic generator on physical-l2."""
    return _registering(monkeypatch, ANY_TGEN)


@pytest.fixture
def fake_tgen_workload(monkeypatch) -> str:
    """Register a workload driving a ``tgen-x`` chassis with a required ``location``."""
    from fabricgym._application.lab_status import first_test

    real = first_test._registry

    def _registry() -> WorkloadRegistry:
        reg = real()
        reg.register(FAKE_TGEN)
        return reg

    monkeypatch.setattr(first_test, "_registry", _registry)
    return FAKE_TGEN.qualified_name
