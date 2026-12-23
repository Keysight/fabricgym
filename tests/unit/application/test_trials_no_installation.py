"""trials.run() for an embedding program: settings and ledger passed explicitly, no installation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from fabricgym import trials
from fabricgym._application.impairments.ledger import Ledger, LedgerEntry, Owner
from fabricgym._application.impairments.session import DanglingImpairments
from fabricgym._config.installation.errors import NoInstallationError
from fabricgym._config.settings import OtelSettings
from fabricgym._domain.impairments.registry import default_registry
from fabricgym._domain.impairments.spec import ImpairmentSpec
from fabricgym._infrastructure.storage.filesystem import FileSystemRepository
from tests.impairment_fakes import FakeImpairment, fake_definition
from tests.unit.application.helpers import minimal_deployed

pytestmark = [pytest.mark.unit, pytest.mark.no_installation]


@pytest.fixture(autouse=True)
def _library_only_fabric_paths() -> None:
    """Override the directory's pin: these tests need the real, absent installation."""


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> dict[str, FakeImpairment]:
    s: dict[str, FakeImpairment] = {}
    monkeypatch.setattr(default_registry, "_defs", {})
    default_registry.register(fake_definition(adapters=s))
    monkeypatch.setattr(default_registry, "discover_plugins", lambda: None)
    return s


def _trial() -> dict[str, float]:
    return {"jct_seconds": 0.01}


def _manual() -> ImpairmentSpec:
    return ImpairmentSpec(name="m", kind="fake", target={"id": "m"})


def test_run_with_explicit_settings_and_ledger_dir_needs_no_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fabricgym._application import trials as trials_mod

    seen: dict[str, Any] = {}

    class FakeCollection:
        def __init__(self, **kw: Any) -> None:
            seen.update(kw)

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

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
    settings = OtelSettings(roll_interval_s=2.0)
    trials.run(
        _trial,
        topology=minimal_deployed("t1"),
        repetitions=1,
        otel=True,
        settings=settings,
        ledger_dir=tmp_path / "ledger",
        storage=FileSystemRepository(results_root=tmp_path / "results"),  # type: ignore[arg-type]
    )
    assert seen["settings"] is settings


def test_run_with_impairments_and_explicit_ledger_dir_records_in_it(
    tmp_path: Path, store: dict[str, FakeImpairment]
) -> None:
    ledger_dir = tmp_path / "ledger"
    held: list[str] = []

    def trial(ctx: Any) -> dict[str, float]:
        ctx.impairments["m"].inject()
        held.extend(e.name for e in Ledger(ledger_dir, "t1").entries())
        ctx.impairments["m"].restore()
        return {"jct_seconds": 0.01}

    trials.run(
        trial,
        topology=minimal_deployed("t1"),
        repetitions=1,
        impairments=[_manual()],
        ledger_dir=ledger_dir,
    )
    assert held == ["m"]
    assert Ledger(ledger_dir, "t1").entries() == []  # restored, so cleared


def test_run_without_ledger_dir_and_no_installation_raises() -> None:
    with pytest.raises(NoInstallationError):
        trials.run(_trial, topology=minimal_deployed("t1"), repetitions=1)


def test_otel_without_settings_and_no_installation_raises(tmp_path: Path) -> None:
    with pytest.raises(NoInstallationError):
        trials.run(
            _trial,
            topology=minimal_deployed("t1"),
            repetitions=1,
            otel=True,
            ledger_dir=tmp_path / "ledger",
            storage=FileSystemRepository(results_root=tmp_path / "results"),  # type: ignore[arg-type]
        )


def test_dangling_ledger_entry_in_explicit_dir_blocks_the_run(tmp_path: Path) -> None:
    ledger_dir = tmp_path / "ledger"
    Ledger(ledger_dir, "t1").add(
        LedgerEntry("old", "tests.fake", {"target": {"id": "old"}}, 1, Owner("other", 1, "x", "r0"))
    )
    with pytest.raises(DanglingImpairments):
        trials.run(_trial, topology=minimal_deployed("t1"), repetitions=1, ledger_dir=ledger_dir)


def test_result_ids_come_from_the_storages_own_tree(tmp_path: Path) -> None:
    from typing import cast
    from unittest.mock import Mock

    from fabricgym._application.orchestrator import RunOrchestrator

    storage = FileSystemRepository(results_root=tmp_path / "results")
    storage.manager.get_next_id = Mock(return_value=41)  # type: ignore[method-assign]
    orchestrator = RunOrchestrator(Mock(), storage=cast(Any, storage))
    assert orchestrator._allocate_result_id() == 41  # no installation: ResultManager() would raise
