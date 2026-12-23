from pathlib import Path
from typing import Any, Optional, cast

import pytest

from fabricgym._application.orchestrator import ResultsRepository
from fabricgym._application.trials import run_trials
from fabricgym._domain.fabric.deployed import (
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.otel import OtelReport
from fabricgym._infrastructure.storage.filesystem import FileSystemRepository

pytestmark = pytest.mark.unit


@pytest.fixture
def topology() -> DeployedTopology:
    node = DeployedNode(
        name="leaf1",
        role=NodeRole.LEAF,
        tier=0,
        profile="adhoc",
        kind="sonic",
        nos_version="unknown",
        control_address="192.0.2.1",
        interfaces=[],
        executor=ExecutorConfig(  # type: ignore[call-arg]
            type="ssh", host="192.0.2.1", interface="eth0"
        ),
    )
    return DeployedTopology(
        name="trials-otel-unit",
        state=DeploymentState.DEPLOYED,
        platform="physical",
        nodes=[node],
        links=[],
    )


def _trial() -> dict[str, float]:
    return {"jct_seconds": 1.0, "throughput_gbps": 1.0}


def test_otel_requires_a_run_scope_without_storage(topology: DeployedTopology) -> None:
    with pytest.raises(ValueError, match="run scope"):
        run_trials(_trial, topology=topology, repetitions=1, otel=True)


def test_otel_requires_a_run_scope_when_storage_declines(topology: DeployedTopology) -> None:
    class NoScope(ResultsRepository):
        def save(self, results: Any) -> Optional[Path]:
            return None

        def run_scope(self, run_id: str) -> None:
            return None

    with pytest.raises(ValueError, match="run scope"):
        run_trials(_trial, topology=topology, repetitions=1, otel=True, storage=NoScope())


def test_otel_collection_is_built_and_passed(
    topology: DeployedTopology, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fabricgym._application import trials as trials_mod

    built: dict[str, Any] = {}

    class FakeCollection:
        endpoint = "http://127.0.0.1:1"

        def __init__(self, **kw: Any) -> None:
            built.update(kw)

        def start(self) -> None:
            built["started"] = True

        def stop(self) -> OtelReport:
            return OtelReport(manifest_block={"status": "ok"})

        def abort(self) -> None:
            pass

        def subscribe(self, *a: Any) -> None:
            pass

        def sync(self, timeout: float | None = None) -> None:
            pass

        def read(self, table: str) -> Any:
            return None

        def emit_spans(self, spans: Any) -> None:
            pass

    monkeypatch.setattr(trials_mod, "_otel_collection_cls", lambda: FakeCollection)
    result = run_trials(
        _trial,
        topology=topology,
        repetitions=1,
        otel=True,
        storage=cast(ResultsRepository, FileSystemRepository(results_root=tmp_path)),
    )
    assert built["started"] is True
    assert built["run_dir"].parent == tmp_path / "runs"
    assert result.results.telemetry_otel == {"status": "ok"}


def test_bad_otel_config_leaves_run_scope_empty(
    topology: DeployedTopology, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The collector is built before any mkdir, so a config error leaves the
    scope empty (cleanly removed) instead of filing the run under debug/."""
    from fabricgym._application import trials as trials_mod
    from fabricgym._infrastructure.telemetry.otel import OtelConfigError

    class Boom:
        def __init__(self, **kw: Any) -> None:
            raise OtelConfigError("bad sink")

    monkeypatch.setattr(trials_mod, "_otel_collection_cls", lambda: Boom)
    results_root = tmp_path / "results"
    with pytest.raises(OtelConfigError, match="bad sink"):
        run_trials(
            _trial,
            topology=topology,
            repetitions=1,
            otel=True,
            storage=cast(ResultsRepository, FileSystemRepository(results_root=results_root)),
        )
    assert not list(tmp_path.rglob("artifacts"))
    assert not list(tmp_path.rglob("plugins"))
    debug = results_root / "debug"  # beside runs/ in the results root
    assert not debug.exists() or not any(debug.iterdir())
