"""State files live in the resolved bootstrap directory, never in HOME or the cwd
(docs/site/contributing/design/installation.md#model). HOME and cwd are empty temporary directories."""

from pathlib import Path

import pytest

from fabricgym._config.installation.api import current

pytestmark = pytest.mark.unit


def _under_bootstrap(path: Path) -> bool:
    return path.is_relative_to(current().bootstrap_dir)


def test_state_files_live_in_the_bootstrap_dir_and_nothing_in_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    from fabricgym._cli import setup
    from fabricgym._infrastructure.telemetry.port_forward import PortForwardManager

    fingerprint = setup._completion_fingerprint_path("zsh")
    assert fingerprint is not None
    paths = [
        fingerprint,
    ]
    assert all(_under_bootstrap(p) for p in paths), paths

    manager = PortForwardManager()
    assert _under_bootstrap(manager.pid_dir) and _under_bootstrap(manager.log_dir)

    home = Path.home()
    assert not list(home.iterdir()), "nothing may be written to HOME"
    assert not (home / ".fabricgym").exists()
    assert not (Path.cwd() / ".fabricgym").exists()


def test_last_deployed_is_in_bootstrap_dir() -> None:
    from fabricgym._cli.run_execution import last_deployed_path

    assert last_deployed_path() == current().bootstrap_dir / "last-deployed.yaml"


def test_containerlab_tmp_is_in_bootstrap_dir() -> None:
    from fabricgym._infrastructure.fabric.containerlab_deployer import deploy_tmp_dir

    assert deploy_tmp_dir() == current().bootstrap_dir / "tmp"
