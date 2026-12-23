"""Where ResultManager puts the results tree.
The temporary installation comes from the autouse fixture in tests/conftest.py."""

import subprocess
from pathlib import Path

import pytest

from fabricgym._config.installation.api import current
from fabricgym._config.installation.errors import NoInstallationError
from fabricgym._config.installation.wizard import write_local
from fabricgym._config.settings import get_settings
from fabricgym._results import ResultManager

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _no_results_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FABRICGYM_RESULTS_ROOT", raising=False)


def pin_setting(value: str) -> None:
    """Pin ``results.base_dir`` in the workspace (a pooled installation a write dirties
    is discarded after the test)."""
    write_local(current().workspace, {"results": {"base_dir": value}})
    get_settings(reload=True)


def test_results_default_to_workspace_results_runs() -> None:
    assert ResultManager().runs_dir == current().workspace / "results" / "runs"


def test_env_beats_setting_beats_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    ws = current().workspace
    pin_setting("elsewhere")
    assert ResultManager().runs_dir == ws / "elsewhere" / "runs"

    pin_setting(str(tmp_path / "abs"))
    assert ResultManager().runs_dir == tmp_path / "abs" / "runs"

    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path / "env"))
    assert ResultManager().runs_dir == tmp_path / "env" / "runs"


def test_env_names_the_results_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """``FABRICGYM_RESULTS_ROOT=/tmp`` puts runs in ``/tmp/runs`` and protection beside it."""
    from fabricgym._results.protection import ProtectionManager

    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path))
    manager = ResultManager()
    assert manager.runs_dir == tmp_path / "runs"
    assert manager.results_root == tmp_path
    assert ProtectionManager(manager).config_file == tmp_path / "protected_runs.json"
    assert manager.repo_root == tmp_path


def test_no_git_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("ResultManager must not shell out to git")

    monkeypatch.setattr(subprocess, "run", boom)
    manager = ResultManager()
    assert manager.runs_dir == current().workspace / "results" / "runs"
    assert manager.repo_root == current().workspace


def test_an_explicit_results_root_needs_no_installation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fabricgym._config.installation import api

    def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("an explicit results root must not look for an installation")

    monkeypatch.setattr(api, "current", boom)
    root = tmp_path / "results"
    assert ResultManager(results_root=root).runs_dir == root / "runs"
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path / "env"))
    assert ResultManager().runs_dir == tmp_path / "env" / "runs"


@pytest.mark.no_installation
def test_no_location_and_no_installation_raises() -> None:
    with pytest.raises(NoInstallationError):
        ResultManager()


@pytest.mark.no_installation
def test_an_explicit_results_root_works_with_no_installation(tmp_path: Path) -> None:
    assert ResultManager(results_root=tmp_path).runs_dir == tmp_path / "runs"


def test_report_dir_is_in_the_results_root() -> None:
    from fabricgym._cli.run_execution import default_report_dir

    manager = ResultManager()
    assert default_report_dir(manager.results_root, "r1") == (
        current().workspace / "results" / "reports" / "r1"
    )


def _beside_runs(manager: ResultManager) -> None:
    from fabricgym._results.protection import ProtectionManager

    root = manager.runs_dir.parent
    assert manager.results_root == root
    assert ProtectionManager(manager).config_file == root / "protected_runs.json"
    assert manager.results_root / "aggregations" == root / "aggregations"


def test_protection_follows_the_runs_dir_for_every_source(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _beside_runs(ResultManager(results_root=tmp_path))

    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path / "data" / "results"))
    env_manager = ResultManager()
    _beside_runs(env_manager)
    assert env_manager.results_root == tmp_path / "data" / "results"

    monkeypatch.delenv("FABRICGYM_RESULTS_ROOT")
    pin_setting("x")
    setting_manager = ResultManager()
    _beside_runs(setting_manager)
    assert setting_manager.results_root == current().workspace / "x"
    assert setting_manager.repo_root == current().workspace


def test_aggregation_output_is_beside_runs(tmp_path: Path) -> None:
    from fabricgym._results.aggregation import RunAggregator

    manager = ResultManager(results_root=tmp_path / "res")
    saved = RunAggregator(manager).save_aggregation({"metrics": {}})
    assert saved.parent == tmp_path / "res" / "aggregations"


def test_report_target_wiring(tmp_path: Path) -> None:
    from fabricgym._cli.run_execution import report_target

    manager = ResultManager(results_root=tmp_path / "res")
    assert report_target(manager.results_root, "r9", None) == tmp_path / "res" / "reports" / "r9"
    assert report_target(manager.results_root, "r9", tmp_path / "out") == tmp_path / "out"


@pytest.mark.parametrize("value", ["./results", "results", "results/", "{ws}/results"])
def test_the_old_wizard_value_names_the_results_root(value: str) -> None:
    """The old wizard's ``./results`` is correct as written: no rewrite and no notice."""
    from fabricgym import installation

    ws = current().workspace
    pin_setting(value.format(ws=ws))
    notices: list[installation.Notice] = []
    remove = installation.add_sink(notices.append)
    try:
        manager = ResultManager()
    finally:
        remove()

    assert manager.runs_dir.resolve() == (ws / "results" / "runs").resolve()
    assert manager.results_root.resolve() == (ws / "results").resolve()
    assert notices == []


def test_the_setting_expands_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    pin_setting("~/fg")
    assert ResultManager().runs_dir == tmp_path / "fg" / "runs"


def test_an_explicit_results_root_holds_everything(tmp_path: Path) -> None:
    """Given R, the manager keeps everything inside R and never reaches above it."""
    from fabricgym._results.protection import ProtectionManager

    root = tmp_path / "r"
    manager = ResultManager(results_root=root)
    assert manager.results_root == root
    assert manager.runs_dir == root / "runs"
    assert manager.repo_root == root
    assert manager._debug_dir == root / "debug"
    assert ProtectionManager(manager).config_file == root / "protected_runs.json"
    assert not hasattr(manager, "base_dir")


def test_a_relative_env_root_is_used_as_given(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The variable is not resolved against the workspace, as the setting is."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", "rel")
    manager = ResultManager()
    assert manager.results_root == Path("rel")
    assert manager.runs_dir == Path("rel") / "runs"


def test_public_results_root_env_wins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fabricgym import installation

    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path / "env"))
    assert installation.results_root() == tmp_path / "env"


def test_public_results_root_relative_setting_is_under_the_workspace() -> None:
    from fabricgym import installation

    assert installation.results_root() == current().workspace / "results"
    pin_setting("elsewhere")
    assert installation.results_root() == current().workspace / "elsewhere"


def test_public_results_root_absolute_setting_is_used_as_is(tmp_path: Path) -> None:
    from fabricgym import installation

    pin_setting(str(tmp_path / "abs"))
    assert installation.results_root() == tmp_path / "abs"


@pytest.mark.no_installation
def test_public_results_root_without_installation_raises() -> None:
    from fabricgym import installation

    with pytest.raises(installation.NoInstallationError):
        installation.results_root()
