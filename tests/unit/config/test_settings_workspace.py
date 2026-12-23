"""Settings and port_forward config load from the installation's workspace config/
(docs/site/contributing/design/installation.md#model). The temporary installation comes from the
autouse fixture in tests/unit/conftest.py."""

from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from fabricgym._cli.config import config_app
from fabricgym._config.installation.api import current
from fabricgym._config.installation.errors import NoInstallationError
from fabricgym._config.installation.wizard import LOCAL_SETTINGS, write_local
from fabricgym._config.settings import get_settings
from fabricgym._infrastructure.telemetry.port_forward import PortForwardManager

pytestmark = pytest.mark.unit


@pytest.fixture
def config_dir() -> Path:
    return current().workspace / "config"


def test_defaults_then_local_override(config_dir: Path) -> None:
    (config_dir / "fabricgym.yaml").write_text(
        yaml.safe_dump(
            {
                "telemetry": {"prometheus_url": "http://shipped:9090"},
                "hosts": {"host1": {"user": "alice"}},
            }
        )
    )
    (config_dir / "fabricgym.local.yaml").write_text(
        yaml.safe_dump({"hosts": {"host2": {"user": "bob"}}})
    )

    settings = get_settings(reload=True)

    assert settings.telemetry.prometheus_url == "http://shipped:9090"
    assert set(settings.hosts) == {"host1", "host2"}


def test_a_stray_pyproject_in_cwd_is_ignored(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = tmp_path / "clone"
    (clone / "config").mkdir(parents=True)
    (clone / "pyproject.toml").touch()
    (clone / "config" / "fabricgym.local.yaml").write_text(
        yaml.safe_dump({"hosts": {"from-clone": {"user": "x"}}})
    )
    monkeypatch.chdir(clone)

    assert "from-clone" not in get_settings(reload=True).hosts


def test_local_file_is_written_by_wizard_path(config_dir: Path) -> None:
    local = config_dir / "fabricgym.local.yaml"
    local.unlink(missing_ok=True)

    result = CliRunner().invoke(config_app, ["add-host", "host9.example"], input="bob\n")

    assert result.exit_code == 0, result.output
    assert yaml.safe_load(local.read_text())["hosts"]["host9.example"]["user"] == "bob"
    assert get_settings(reload=True).hosts["host9.example"].user == "bob"


def test_wizard_writes_where_settings_read(config_dir: Path) -> None:
    (config_dir / "fabricgym.local.yaml").unlink(missing_ok=True)

    write_local(current().workspace, {"results": {"base_dir": "/data/results"}})

    assert (current().workspace / LOCAL_SETTINGS) == config_dir / "fabricgym.local.yaml"
    assert get_settings(reload=True).results.base_dir == "/data/results"


@pytest.mark.no_installation
def test_get_settings_raises_with_no_installation() -> None:
    with pytest.raises(NoInstallationError):
        get_settings(reload=True)


def test_port_forward_reads_workspace_config(config_dir: Path) -> None:
    (config_dir / "port_forward.yaml").write_text(
        "services:\n  prom: {local: 9190, remote: 9090}\n"
        "hosts:\n  shipped-host: {ssh: shipped.example}\n"
    )
    (config_dir / "port_forward.local.yaml").write_text("hosts:\n  my-host: {ssh: mine.example}\n")

    manager = PortForwardManager()

    assert manager.config_path == config_dir / "port_forward.yaml"
    assert set(manager.config.hosts) == {"shipped-host", "my-host"}


@pytest.mark.no_installation
def test_port_forward_with_explicit_path_needs_no_installation(tmp_path: Path) -> None:
    path = tmp_path / "pf.yaml"
    path.write_text("services: {}\nhosts: {}\n")

    assert PortForwardManager(config_path=path).config_path == path


@pytest.mark.no_installation
def test_port_forward_raises_with_no_installation() -> None:
    with pytest.raises(NoInstallationError):
        PortForwardManager()


def test_config_show_prints_the_workspace_paths(config_dir: Path) -> None:
    result = CliRunner().invoke(config_app, ["show"], terminal_width=500)

    assert result.exit_code == 0, result.output
    assert str(config_dir / "fabricgym.yaml") in result.output
    assert str(config_dir / "fabricgym.local.yaml") in result.output
