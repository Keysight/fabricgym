"""Tests for the config command's local-settings helpers."""

from unittest.mock import patch

from fabricgym._cli.config import _get_local_config_path, _local_config_exists


class TestConfigSetupHelpers:
    """Test helper functions."""

    def test_get_local_config_path(self):
        """The local config lives in the installation workspace's config/."""
        from fabricgym._config.installation.api import current

        path = _get_local_config_path()
        assert path == current().workspace / "config" / "fabricgym.local.yaml"

    @patch("fabricgym._cli.config._get_local_config_path")
    def test_local_config_exists_true(self, mock_path, tmp_path):
        """Test checking if local config exists."""
        config_file = tmp_path / "fabricgym.local.yaml"
        config_file.write_text("hosts: {}")
        mock_path.return_value = config_file

        assert _local_config_exists() is True

    @patch("fabricgym._cli.config._get_local_config_path")
    def test_local_config_exists_false(self, mock_path, tmp_path):
        """Test checking when local config doesn't exist."""
        config_file = tmp_path / "fabricgym.local.yaml"
        mock_path.return_value = config_file

        assert _local_config_exists() is False
