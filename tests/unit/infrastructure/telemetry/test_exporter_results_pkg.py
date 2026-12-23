"""The exporter sees the installed fabricgym._results package, and fails loudly without it."""

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

import fabricgym._results
from fabricgym._config.installation.api import current
from fabricgym._config.installation.errors import InstallationError, NoInstallationError
from fabricgym._config.installation.wizard import write_local
from fabricgym._config.settings import get_settings
from fabricgym._infrastructure.docker_utils import DockerComposeCommand
from fabricgym._infrastructure.telemetry import DockerComposeManager

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
COMPOSE = REPO / "telemetry" / "docker-compose.yml"
EXPORTER = REPO / "telemetry" / "exporters" / "fabricgym_exporter.py"


@pytest.fixture(autouse=True)
def _no_other_stacks(monkeypatch):
    """These tests mock every subprocess call as the compose call; the host
    holds no other stack, so the project is this installation's
    (test_compose_project.py covers the lookup against a fake Docker)."""
    monkeypatch.setattr(
        "fabricgym._infrastructure.telemetry.docker_manager._compose_containers",
        lambda *filters: [],
    )


def test_up_passes_the_installed_results_package(tmp_path, monkeypatch) -> None:
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    with patch(
        "fabricgym._infrastructure.telemetry.docker_manager.detect_docker_compose",
        return_value=DockerComposeCommand(cmd=["docker", "compose"], version="v2"),
    ):
        manager = DockerComposeManager(tmp_path)
    with patch("fabricgym._infrastructure.telemetry.docker_manager.subprocess.run") as run:
        run.return_value = MagicMock()
        manager.up(env={"FABRICGYM_EXPORTER_PORT": "9109"})
    env = run.call_args.kwargs["env"]
    assert env["FABRICGYM_RESULTS_PKG"] == str(Path(fabricgym._results.__file__).resolve().parent)
    assert env["FABRICGYM_EXPORTER_PORT"] == "9109"


def _compose_env(tmp_path) -> dict[str, str]:
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    with patch(
        "fabricgym._infrastructure.telemetry.docker_manager.detect_docker_compose",
        return_value=DockerComposeCommand(cmd=["docker", "compose"], version="v2"),
    ):
        manager = DockerComposeManager(tmp_path)
    with patch("fabricgym._infrastructure.telemetry.docker_manager.subprocess.run") as run:
        run.return_value = MagicMock()
        manager.up()
    env: dict[str, str] = run.call_args.kwargs["env"]
    return env


def test_runs_root_defaults_to_the_absolute_workspace_runs_dir(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("FABRICGYM_RESULTS_ROOT", raising=False)
    root = Path(_compose_env(tmp_path)["FABRICGYM_RUNS_ROOT"])
    assert root.is_absolute()
    assert root == (current().workspace / "results" / "runs").resolve()


def test_runs_root_follows_an_absolute_results_root(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path / "data"))
    assert _compose_env(tmp_path)["FABRICGYM_RUNS_ROOT"] == str((tmp_path / "data/runs").resolve())


def test_runs_root_follows_an_absolute_base_dir_setting(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("FABRICGYM_RESULTS_ROOT", raising=False)
    root = tmp_path / "setting-root"
    write_local(current().workspace, {"results": {"base_dir": str(root)}})
    get_settings(reload=True)
    assert _compose_env(tmp_path)["FABRICGYM_RUNS_ROOT"] == str((root / "runs").resolve())


def test_up_creates_the_runs_root_as_the_user(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path / "fresh"))
    _compose_env(tmp_path)
    assert (tmp_path / "fresh" / "runs").is_dir()


def test_up_without_an_installation_raises_installation_error(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("FABRICGYM_RESULTS_ROOT", raising=False)
    with patch(
        "fabricgym._config.installation.api.current", side_effect=NoInstallationError("none")
    ):
        with pytest.raises(InstallationError):
            _compose_env(tmp_path)


def test_telemetry_start_reports_a_missing_installation(monkeypatch) -> None:
    from typer.testing import CliRunner

    from fabricgym._cli.telemetry import telemetry_app

    with (
        patch("fabricgym._infrastructure.telemetry.DockerComposeManager") as manager,
        patch("fabricgym._config.settings.get_settings") as settings,
    ):
        settings.return_value.telemetry.get_port_map.return_value = {}
        settings.return_value.telemetry.get_port_env.return_value = {}
        manager.check_ports.return_value = []
        manager.return_value.up.side_effect = NoInstallationError("no installation found")
        result = CliRunner().invoke(telemetry_app, ["start"])
    assert result.exit_code == 1
    assert "no installation found" in result.output


def test_exporter_exits_when_artifacts_root_missing(tmp_path, monkeypatch) -> None:
    spec = importlib.util.spec_from_file_location("fabricgym_exporter_under_test", EXPORTER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.syspath_prepend(str(EXPORTER.parent))
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path / "absent"))
    with pytest.raises(SystemExit) as exc:
        module.require_artifacts_root()
    assert "FABRICGYM_RESULTS_ROOT" in str(exc.value.code)
    (tmp_path / "runs").mkdir()
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path))  # an empty runs/ is fine
    module.require_artifacts_root()


def test_compose_mounts_defaulted_results_package() -> None:
    services = yaml.safe_load(COMPOSE.read_text())["services"]
    default = "${FABRICGYM_RESULTS_PKG:-../fabricgym/_results}"
    assert f"{default}:/pylib/fabricgym/_results:ro" in services["fabricgym_exporter"]["volumes"]
    runs = "${FABRICGYM_RUNS_ROOT:-../results/runs}"
    exporter = services["fabricgym_exporter"]
    # FABRICGYM_RESULTS_ROOT names the results root, so the runs dir is its runs/
    assert f"{runs}:/results/runs:ro" in exporter["volumes"]
    assert "FABRICGYM_RESULTS_ROOT=/results" in exporter["environment"]


def test_exporter_exits_when_results_library_missing(monkeypatch) -> None:
    spec = importlib.util.spec_from_file_location("fabricgym_exporter_under_test", EXPORTER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setitem(sys.modules, "fabricgym._results", None)
    with pytest.raises(SystemExit) as exc:
        module.require_results_library()
    assert "fabricgym._results" in str(exc.value.code)


def test_exporter_exits_when_the_root_has_no_runs_dir(tmp_path, monkeypatch) -> None:
    """A compose file that mounts the runs dir as the root (the old layout) fails loudly."""
    spec = importlib.util.spec_from_file_location("fabricgym_exporter_runs_check", EXPORTER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.syspath_prepend(str(EXPORTER.parent))
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path))
    with pytest.raises(SystemExit) as exc:
        module.require_artifacts_root()
    assert str(tmp_path / "runs") in str(exc.value.code)
    (tmp_path / "runs").mkdir()
    module.require_artifacts_root()


def test_exporter_finds_the_latest_run_with_only_the_results_library(tmp_path) -> None:
    """Under the container's conditions (the exporter dir and the results library
    mounted alone as fabricgym/_results), the exporter finds the latest run."""
    lib = tmp_path / "lib"
    shutil.copytree(
        Path(fabricgym._results.__file__).parent,
        lib / "fabricgym" / "_results",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    app = tmp_path / "srv" / "app"
    shutil.copytree(EXPORTER.parent, app, ignore=shutil.ignore_patterns("__pycache__"))
    root = tmp_path / "results"
    run = fabricgym._results.ResultManager(results_root=root).create_run()
    (run.path / "manifest.json").write_text('{"metrics": {"throughput_gbps": 42.5}}')
    probe = (
        "import importlib.util, fabricgym, fabricgym_exporter as e\n"
        "assert fabricgym.__file__ is None  # a namespace package: no core __init__\n"
        "assert importlib.util.find_spec('fabricgym._config') is None\n"
        "print(e.find_latest_manifest())\n"
        "print(e.build_metrics_payload())\n"
    )
    result = subprocess.run(
        [sys.executable, "-S", "-c", probe],
        cwd=app,
        env={"PYTHONPATH": str(lib), "FABRICGYM_RESULTS_ROOT": str(root)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert str(run.path / "manifest.json") in result.stdout
    assert "fabricgym_artifacts_found 1" in result.stdout
    assert "fabricgym_throughput_gbps 42.5" in result.stdout


def test_the_results_library_alone_takes_its_root_from_the_environment(tmp_path) -> None:
    """With the results library mounted alone, as the exporter's container does, and
    FABRICGYM_RESULTS_ROOT set, ResultManager() with no argument must find the runs
    without fabricgym's installation config."""
    lib = tmp_path / "lib"
    shutil.copytree(
        Path(fabricgym._results.__file__).parent,
        lib / "fabricgym" / "_results",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    root = tmp_path / "results"
    run = fabricgym._results.ResultManager(results_root=root).create_run()
    probe = (
        "import importlib.util\n"
        "from fabricgym._results import ResultManager\n"
        "assert importlib.util.find_spec('fabricgym._config') is None\n"
        "m = ResultManager()\n"
        "print(m.results_root)\n"
        "print([r.path.name for r in m.list_runs()])\n"
    )
    result = subprocess.run(
        [sys.executable, "-S", "-c", probe],
        cwd=tmp_path,
        env={"PYTHONPATH": str(lib), "FABRICGYM_RESULTS_ROOT": str(root)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert str(root) in result.stdout
    assert run.path.name in result.stdout
