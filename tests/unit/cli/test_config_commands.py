"""Unit tests for config CLI commands (show, add-host, upgrade)."""

from unittest.mock import Mock, patch

import yaml
from typer.testing import CliRunner

from fabricgym._cli.config import config_app

runner = CliRunner()


class TestConfigShow:
    """Test 'fabricgym config show' command."""

    @patch("fabricgym._config.get_settings")
    def test_shows_configuration(self, mock_get_settings):
        """Test that config show displays current settings."""
        mock_settings = Mock()
        mock_settings.get_version_info.return_value = {
            "current": 1,
            "latest": 1,
            "needs_upgrade": False,
        }
        mock_settings.telemetry.prometheus_url = "http://localhost:9090"
        mock_settings.results.base_dir = "./results"
        mock_settings.workload_defaults.message_sizes_mb = [256.0, 1024.0]
        mock_settings.workload_defaults.repetitions = 3
        mock_settings.workload_defaults.quiet = False
        mock_settings.containerlab.cleanup_after_run = True
        mock_settings.hosts = {}
        mock_get_settings.return_value = mock_settings

        result = runner.invoke(config_app, ["show"])

        assert result.exit_code == 0
        assert "FabricGym Configuration" in result.stdout
        assert "http://localhost:9090" in result.stdout
        assert "Results root: ./results" in result.stdout
        assert "./results" in result.stdout

    @patch("fabricgym._config.get_settings")
    def test_shows_upgrade_notice_when_outdated(self, mock_get_settings):
        """Test upgrade notice when config is outdated."""
        mock_settings = Mock()
        mock_settings.get_version_info.return_value = {
            "current": 0,
            "latest": 1,
            "needs_upgrade": True,
        }
        mock_settings.telemetry.prometheus_url = "http://localhost:9090"
        mock_settings.results.base_dir = "./results"
        mock_settings.workload_defaults.message_sizes_mb = [256.0]
        mock_settings.workload_defaults.repetitions = 1
        mock_settings.workload_defaults.quiet = False
        mock_settings.containerlab.cleanup_after_run = True
        mock_settings.hosts = {}
        mock_get_settings.return_value = mock_settings

        result = runner.invoke(config_app, ["show"])

        assert result.exit_code == 0
        assert "available" in result.stdout or "upgrade" in result.stdout.lower()

    @patch("fabricgym._config.get_settings")
    def test_shows_hosts_when_configured(self, mock_get_settings):
        """Test that configured hosts are displayed."""
        mock_host = Mock()
        mock_host.alias = "agent"
        mock_host.user = "testuser"
        mock_host.key_file = "/home/user/.ssh/id_rsa"

        mock_settings = Mock()
        mock_settings.get_version_info.return_value = {
            "current": 1,
            "latest": 1,
            "needs_upgrade": False,
        }
        mock_settings.telemetry.prometheus_url = "http://localhost:9090"
        mock_settings.results.base_dir = "./results"
        mock_settings.workload_defaults.message_sizes_mb = [256.0]
        mock_settings.workload_defaults.repetitions = 1
        mock_settings.workload_defaults.quiet = False
        mock_settings.containerlab.cleanup_after_run = True
        mock_settings.hosts = {"host0.example.com": mock_host}
        mock_get_settings.return_value = mock_settings

        result = runner.invoke(config_app, ["show"])

        assert result.exit_code == 0
        assert "host0.example.com" in result.stdout
        assert "testuser" in result.stdout


class TestConfigAddHost:
    """Test 'fabricgym config add-host' command."""

    @patch("fabricgym._config.get_validator")
    def test_adds_host_successfully(self, mock_get_validator):
        """Test adding SSH host configuration."""
        mock_validator = Mock()
        mock_get_validator.return_value = mock_validator

        result = runner.invoke(
            config_app,
            ["add-host", "host0.example.com"],
            input="testuser\n",
        )

        assert result.exit_code == 0
        assert "host0.example.com" in result.stdout
        mock_validator._save_host_config.assert_called_once_with("host0.example.com", "testuser")

    @patch("fabricgym._config.get_validator")
    def test_handles_save_error(self, mock_get_validator):
        """Test error handling when saving host config fails."""
        mock_validator = Mock()
        mock_validator._save_host_config.side_effect = Exception("Permission denied")
        mock_get_validator.return_value = mock_validator

        result = runner.invoke(
            config_app,
            ["add-host", "host0.example.com"],
            input="testuser\n",
        )

        assert result.exit_code == 1
        assert "Failed" in result.stdout


class TestConfigUpgrade:
    """Test 'fabricgym config upgrade' command."""

    @patch("fabricgym._cli.config._get_local_config_path")
    def test_no_local_config(self, mock_path, tmp_path):
        """Test upgrade when no local config exists."""
        mock_path.return_value = tmp_path / "nonexistent.yaml"

        result = runner.invoke(config_app, ["upgrade"])

        assert result.exit_code == 0
        assert "No local config found" in result.stdout

    @patch("fabricgym._config.get_settings")
    @patch("fabricgym._cli.config._get_local_config_path")
    def test_already_up_to_date(self, mock_path, mock_get_settings, tmp_path):
        """Test upgrade when config is already up to date."""
        config_file = tmp_path / "fabricgym.local.yaml"
        config_file.write_text("config_version: 1\n")
        mock_path.return_value = config_file

        mock_settings = Mock()
        mock_settings.get_version_info.return_value = {
            "current": 1,
            "latest": 1,
            "needs_upgrade": False,
        }
        mock_get_settings.return_value = mock_settings

        result = runner.invoke(config_app, ["upgrade"])

        assert result.exit_code == 0
        assert "up to date" in result.stdout

    def test_upgrades_from_v0_asking_the_library_questions(self):
        """The upgrade asks core's unanswered setup questions and keeps existing settings."""
        from fabricgym._config.installation.api import current
        from fabricgym._config.settings import CURRENT_CONFIG_VERSION, get_settings

        config_file = current().workspace / "config" / "fabricgym.local.yaml"
        config_file.write_text("config_version: 0\nhosts:\n  host0:\n    user: testuser\n")
        get_settings(reload=True)

        from fabricgym._config.installation import wizard
        from fabricgym._config.installation.api import setup_questions

        asked = wizard.unanswered(
            setup_questions(current()), wizard.read_local(current().workspace)
        )
        assert "workload_defaults.message_sizes_mb" in [q.key for q in asked]
        # Message sizes "256,1024", Enter (the default) for every other question.
        answers = [
            "256,1024" if q.key == "workload_defaults.message_sizes_mb" else "" for q in asked
        ]
        result = runner.invoke(config_app, ["upgrade"], input="\n".join(answers) + "\n")

        assert result.exit_code == 0, result.output
        assert "upgraded" in result.stdout.lower()
        config = yaml.safe_load(config_file.read_text())
        assert config["config_version"] == CURRENT_CONFIG_VERSION
        assert config["workload_defaults"]["message_sizes_mb"] == [256.0, 1024.0]
        assert config["containerlab"]["cleanup_after_run"] is True
        assert config["hosts"]["host0"]["user"] == "testuser"


class TestConfigAppStructure:
    """Test config app structure."""

    def test_config_app_has_commands(self):
        """Test that config app has registered commands."""
        result = runner.invoke(config_app, ["--help"])

        assert result.exit_code == 0
        assert "show" in result.stdout
        assert "add-host" in result.stdout
        assert "upgrade" in result.stdout


def test_upgrade_leaves_the_old_wizard_results_value_alone():
    """``./results`` names the results root as written: a current-version file is up to date."""
    from fabricgym._config.installation.api import current
    from fabricgym._config.settings import CURRENT_CONFIG_VERSION, get_settings

    config_file = current().workspace / "config" / "fabricgym.local.yaml"
    body = (
        f"config_version: {CURRENT_CONFIG_VERSION}\nresults:\n  base_dir: ./results\n"
        "hosts:\n  host0:\n    user: testuser\n"
    )
    config_file.write_text(body)
    get_settings(reload=True)

    result = runner.invoke(config_app, ["upgrade"])

    assert result.exit_code == 0, result.output
    assert "up to date" in result.stdout
    assert config_file.read_text() == body
