import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from fabricgym._domain.otel import OtelReport
from tests.fabric_paths_helpers import pin, pinned_paths, shipped_platforms_library

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "lab_status"


class _NoDockerOtel:
    """Stands in for OtelCollection in CLI unit tests: no containers."""

    endpoint = "http://127.0.0.1:9"

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs

    def start(self) -> None:
        pass

    def stop(self) -> OtelReport:
        # The workload pushed one metric point, so a workload that declares
        # otlp (see `workload_pushes_otlp`) passes the telemetry verdict.
        return OtelReport(manifest_block={"status": "ok", "signals": {"metrics": {"accepted": 1}}})

    def abort(self) -> None:
        pass

    def subscribe(self, metric_names: Any, callback: Any) -> None:
        pass

    def sync(self, timeout: float | None = None) -> None:
        pass

    def read(self, table: str) -> Any:
        raise AssertionError("CLI unit tests don't read OTel tables")

    def emit_spans(self, spans: Any) -> None:
        raise AssertionError("CLI unit tests don't emit spans")


@pytest.fixture(autouse=True)
def _no_docker_otel(monkeypatch: pytest.MonkeyPatch) -> None:
    import fabricgym._infrastructure.telemetry.otel as otel_pkg

    monkeypatch.setattr(otel_pkg, "OtelCollection", _NoDockerOtel)


@pytest.fixture
def workload_pushes_otlp(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every workload declares `otlp`, so a run expects telemetry without a node source.

    For tests about something other than telemetry whose fixture nodes declare
    `telemetry: none` (or bound files with no nodes): a CLI run that would
    record nothing is refused before deploy (test_run_telemetry_refusal.py).
    """
    import dataclasses

    from fabricgym._domain.workloads.registry import default_registry

    real_get = default_registry.get
    monkeypatch.setattr(
        default_registry,
        "get",
        lambda kind: dataclasses.replace(real_get(kind), telemetry=["otlp"]),
    )


@pytest.fixture
def cwd_workspace(monkeypatch):
    """The working directory is the workspace (see ``cwd_is_workspace``)."""
    from tests.fabric_paths_helpers import cwd_is_workspace

    cwd_is_workspace(monkeypatch)


@pytest.fixture(autouse=True)
def _a_terminal_on_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    """CliRunner's stdin is not a terminal; the setup wizard tests answer as if it were."""
    from fabricgym._cli import setup as setup_cli

    monkeypatch.setattr(setup_cli, "_stdin_is_terminal", lambda: True)


@pytest.fixture(autouse=True)
def _a_terminal_for_deploy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Same for `fabric deploy`'s confirmation: tests answer as if at a terminal."""
    from fabricgym._cli import fabric as fabric_cli

    monkeypatch.setattr(fabric_cli, "_stdin_is_terminal", lambda: True)


@pytest.fixture
def make_lab(monkeypatch, tmp_path: Path) -> Callable[[str], Path]:
    library = shipped_platforms_library(tmp_path)
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path / "results"))
    # A real build reads the platform's default profiles from the library.
    shutil.copytree(FIXTURES.parents[2] / "fabric" / "profiles", library / "profiles")

    def _make(name: str) -> Path:
        root = tmp_path / name
        shutil.copytree(FIXTURES / name, root)
        pin(monkeypatch, pinned_paths(library, root / "fabric"))
        return root

    return _make
