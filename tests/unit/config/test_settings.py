"""Tests for FabricGym settings and configuration."""

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from fabricgym._config.settings import (
    CollectorSettings,
    ConfigError,
    ConfigValidator,
    ContainerlabSettings,
    FabricGymSettings,
    HostConfig,
    ResultsSettings,
    TelemetrySettings,
    WorkloadDefaults,
    get_settings,
)


class TestHostConfig:
    """Tests for HostConfig model."""

    def test_minimal_config(self):
        """Test host with no configuration."""
        config = HostConfig()
        assert config.user is None
        assert config.alias is None

    def test_with_user(self):
        """Test host with username."""
        config = HostConfig(user="alice")
        assert config.user == "alice"

    def test_get_ssh_target_with_user(self):
        """Test SSH target with username."""
        config = HostConfig(user="alice")
        target = config.get_ssh_target("server.example.com")
        assert target == "alice@server.example.com"

    def test_get_ssh_target_without_user(self):
        """Test SSH target without username."""
        config = HostConfig()
        target = config.get_ssh_target("server.example.com")
        assert target == "server.example.com"

    def test_with_alias_and_key(self):
        """Test host with alias and key file."""
        config = HostConfig(user="bob", alias="myserver", key_file="~/.ssh/custom_key")
        assert config.alias == "myserver"
        assert config.key_file == "~/.ssh/custom_key"


class TestTelemetrySettings:
    """Tests for TelemetrySettings model."""

    def test_defaults(self):
        """Test default telemetry settings."""
        settings = TelemetrySettings()
        assert settings.prometheus_url == "http://localhost:9090"
        assert settings.scrape_interval_sec == 1

    def test_custom_urls(self):
        """Test custom telemetry URLs."""
        settings = TelemetrySettings(prometheus_url="http://remote:9090")
        assert settings.prometheus_url == "http://remote:9090"

    def test_url_validation(self):
        """Test URL validation."""
        with pytest.raises(ValueError, match="must start with http"):
            TelemetrySettings(prometheus_url="invalid-url")

    def test_url_trailing_slash_removed(self):
        """Test trailing slash is removed."""
        settings = TelemetrySettings(prometheus_url="http://localhost:9090/")
        assert settings.prometheus_url == "http://localhost:9090"

    def test_default_ports(self):
        """Test default port values."""
        settings = TelemetrySettings()
        assert settings.fabricgym_exporter_port == 9108

    def test_custom_ports(self):
        """Test custom port values."""
        settings = TelemetrySettings(fabricgym_exporter_port=9999)
        assert settings.fabricgym_exporter_port == 9999

    def test_port_validation_too_low(self):
        """Test port below 1024 is rejected."""
        with pytest.raises(ValueError):
            TelemetrySettings(fabricgym_exporter_port=80)

    def test_port_validation_too_high(self):
        """Test port above 65535 is rejected."""
        with pytest.raises(ValueError):
            TelemetrySettings(fabricgym_exporter_port=70000)


class TestTelemetrySettingsHelpers:
    """Tests for TelemetrySettings helper methods."""

    def test_get_port_env_defaults(self):
        """Test get_port_env returns correct env vars with defaults."""
        settings = TelemetrySettings()
        env = settings.get_port_env()
        assert env["FABRICGYM_EXPORTER_PORT"] == "9108"

    def test_get_port_env_custom(self):
        """Test get_port_env with custom ports."""
        settings = TelemetrySettings(fabricgym_exporter_port=9999)
        env = settings.get_port_env()
        assert env["FABRICGYM_EXPORTER_PORT"] == "9999"

    def test_get_port_map_defaults(self):
        """Test get_port_map returns correct service-to-port mapping."""
        settings = TelemetrySettings()
        port_map = settings.get_port_map()
        assert port_map["fabricgym_exporter"] == 9108

    def test_get_port_map_custom(self):
        """Test get_port_map with custom ports."""
        settings = TelemetrySettings(fabricgym_exporter_port=9999)
        port_map = settings.get_port_map()
        assert port_map["fabricgym_exporter"] == 9999


class TestResultsSettings:
    """Tests for ResultsSettings model."""

    def test_defaults(self):
        """Test default results settings."""
        settings = ResultsSettings()
        assert settings.base_dir == "results"

    def test_custom_dir(self):
        """Test custom results directory."""
        settings = ResultsSettings(base_dir="/custom/path")
        assert settings.base_dir == "/custom/path"


class TestFabricGymSettings:
    """Tests for FabricGymSettings model."""

    def test_empty_settings(self):
        """Test settings with no hosts."""
        settings = FabricGymSettings()
        assert len(settings.hosts) == 0
        assert settings.telemetry.prometheus_url == "http://localhost:9090"

    def test_unknown_top_level_key_is_refused(self):
        """A section core does not define (one a release removed, say) is an error, not ignored."""
        with pytest.raises(ValidationError, match="extra_forbidden"):
            FabricGymSettings(**{"no_such_section": {"api_url": "https://x.example.com"}})

    def test_with_hosts(self):
        """Test settings with host configuration."""
        settings = FabricGymSettings(
            hosts={
                "server1.example.com": HostConfig(user="alice"),
                "server2.example.com": HostConfig(user="bob"),
            }
        )
        assert len(settings.hosts) == 2
        assert settings.hosts["server1.example.com"].user == "alice"

    def test_get_host_configured(self):
        """Test get_host for configured host."""
        settings = FabricGymSettings(hosts={"server.example.com": HostConfig(user="alice")})
        config = settings.get_host("server.example.com")
        assert config.user == "alice"

    def test_get_host_not_configured(self):
        """Test get_host for unconfigured host returns empty config."""
        settings = FabricGymSettings()
        config = settings.get_host("unknown.example.com")
        assert config.user is None

    def test_is_host_configured(self):
        """Test is_host_configured."""
        settings = FabricGymSettings(hosts={"server.example.com": HostConfig(user="alice")})
        assert settings.is_host_configured("server.example.com") is True
        assert settings.is_host_configured("unknown.example.com") is False

    def test_get_ssh_target_with_user(self):
        """Test get_ssh_target with configured user."""
        settings = FabricGymSettings(hosts={"server.example.com": HostConfig(user="alice")})
        target = settings.get_ssh_target("server.example.com")
        assert target == "alice@server.example.com"

    def test_get_ssh_target_without_user(self):
        """Test get_ssh_target without configured user."""
        settings = FabricGymSettings()
        target = settings.get_ssh_target("server.example.com")
        assert target == "server.example.com"

    def test_get_ssh_target_require_user_fails(self):
        """Test get_ssh_target with require_user raises error."""
        settings = FabricGymSettings()
        with pytest.raises(ValueError, match="SSH user not configured"):
            settings.get_ssh_target("server.example.com", require_user=True)


class TestConfigValidator:
    """Tests for ConfigValidator."""

    def test_validator_creation(self, tmp_path):
        """Test validator can be created."""
        settings = FabricGymSettings()
        validator = ConfigValidator(settings, tmp_path)
        assert validator.settings == settings
        assert validator.repo_root == tmp_path

    def test_is_interactive_false(self):
        """Test is_interactive returns False in tests."""
        settings = FabricGymSettings()
        validator = ConfigValidator(settings, Path.cwd())
        # In pytest, stdin/stdout are not TTYs
        assert validator._is_interactive() is False

    def test_validate_host_access_configured(self):
        """Test validation passes for configured host."""
        settings = FabricGymSettings(hosts={"server.example.com": HostConfig(user="alice")})
        validator = ConfigValidator(settings, Path.cwd())

        # Should not raise
        validator.validate_host_access("server.example.com", require_user=True)

    def test_validate_host_access_missing_non_interactive(self):
        """Test validation fails for unconfigured host (non-interactive)."""
        settings = FabricGymSettings()
        validator = ConfigValidator(settings, Path.cwd())

        with pytest.raises(ConfigError, match="no SSH user for server.example.com"):
            validator.validate_host_access("server.example.com", require_user=True)

    def test_validate_host_access_not_required(self):
        """Test validation passes when user not required."""
        settings = FabricGymSettings()
        validator = ConfigValidator(settings, Path.cwd())

        # Should not raise
        validator.validate_host_access("server.example.com", require_user=False)

    def test_save_host_config(self, tmp_path):
        """Test saving host config creates file."""
        settings = FabricGymSettings()
        validator = ConfigValidator(settings, tmp_path)

        validator._save_host_config("server.example.com", "alice")

        # Check file was created
        local_config = tmp_path / "config" / "fabricgym.local.yaml"
        assert local_config.exists()

        # Check content
        with open(local_config) as f:
            data = yaml.safe_load(f)

        assert data["hosts"]["server.example.com"]["user"] == "alice"

    def test_save_host_config_updates_existing(self, tmp_path):
        """Test saving adds to existing config."""
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        local_config = config_dir / "fabricgym.local.yaml"

        # Create existing config
        existing = {"hosts": {"host1.example.com": {"user": "bob"}}}
        with open(local_config, "w") as f:
            yaml.dump(existing, f)

        settings = FabricGymSettings()
        validator = ConfigValidator(settings, tmp_path)

        # Add another host
        validator._save_host_config("host2.example.com", "alice")

        # Check both hosts present
        with open(local_config) as f:
            data = yaml.safe_load(f)

        assert data["hosts"]["host1.example.com"]["user"] == "bob"
        assert data["hosts"]["host2.example.com"]["user"] == "alice"


class TestGetSettings:
    """Tests for get_settings function."""

    def test_get_settings_caches(self):
        """Test get_settings returns cached instance."""
        settings1 = get_settings(reload=True)

        assert get_settings() is settings1

    def test_get_settings_loads_from_yaml(self):
        """Test get_settings loads and merges the workspace's YAML files."""
        from fabricgym._config.installation.api import current

        config_dir = current().workspace / "config"
        with open(config_dir / "fabricgym.yaml", "w") as f:
            yaml.dump(
                {
                    "telemetry": {"prometheus_url": "http://test:9090"},
                    "hosts": {"host1": {"user": "alice"}},
                },
                f,
            )
        with open(config_dir / "fabricgym.local.yaml", "w") as f:
            yaml.dump({"hosts": {"host2": {"user": "bob"}}}, f)

        settings = get_settings(reload=True)

        assert settings.telemetry.prometheus_url == "http://test:9090"
        assert "host1" in settings.hosts
        assert "host2" in settings.hosts


class TestWorkloadDefaults:
    """Tests for WorkloadDefaults model."""

    def test_defaults(self):
        """Test default workload parameters."""
        defaults = WorkloadDefaults()
        assert defaults.message_sizes_mb == [256]
        assert defaults.repetitions == 1
        assert defaults.quiet is False

    def test_custom_values(self):
        """Test custom workload defaults."""
        defaults = WorkloadDefaults(message_sizes_mb=[256, 1024], repetitions=3, quiet=True)
        assert defaults.message_sizes_mb == [256, 1024]
        assert defaults.repetitions == 3
        assert defaults.quiet is True

    def test_repetitions_validation(self):
        """Test repetitions must be >= 1."""
        with pytest.raises(ValueError):
            WorkloadDefaults(repetitions=0)


class TestContainerlabSettings:
    """Tests for ContainerlabSettings model."""

    def test_defaults(self):
        """Test default containerlab settings."""
        settings = ContainerlabSettings()
        assert settings.cleanup_after_run is True

    def test_custom_values(self):
        """Test custom containerlab settings."""
        settings = ContainerlabSettings(cleanup_after_run=False)
        assert settings.cleanup_after_run is False

    def test_retired_keys_in_an_existing_config_still_load(self):
        """warn_on_mixed_topology and prompt_before_replace were never acted on and
        are gone; a config file that still names them loads, ignoring them."""
        settings = ContainerlabSettings(warn_on_mixed_topology=False, prompt_before_replace=False)
        assert not hasattr(settings, "warn_on_mixed_topology")


class TestFabricGymSettingsWithNewFields:
    """Tests for FabricGymSettings with new workload_defaults and containerlab fields."""

    def test_empty_settings_has_defaults(self):
        """Test that empty settings use model defaults."""
        settings = FabricGymSettings()
        assert settings.workload_defaults.message_sizes_mb == [256]
        assert settings.workload_defaults.repetitions == 1
        assert settings.containerlab.cleanup_after_run is True

    def test_load_from_yaml_with_new_fields(self, tmp_path):
        """Test loading config with new fields from YAML."""
        config_data = {
            "workload_defaults": {
                "message_sizes_mb": [256, 1024, 2048],
                "repetitions": 5,
                "quiet": True,
            },
            "containerlab": {"cleanup_after_run": False, "warn_on_mixed_topology": False},
        }

        settings = FabricGymSettings(**config_data)

        assert settings.workload_defaults.message_sizes_mb == [256, 1024, 2048]
        assert settings.workload_defaults.repetitions == 5
        assert settings.workload_defaults.quiet is True
        assert settings.containerlab.cleanup_after_run is False


class TestConfigVersioning:
    """Tests for config version tracking."""

    def test_default_version_is_current(self):
        """Test that default settings have current version."""
        from fabricgym._config.settings import CURRENT_CONFIG_VERSION

        settings = FabricGymSettings()
        assert settings.config_version == CURRENT_CONFIG_VERSION

    def test_needs_upgrade_false_when_current(self):
        """Test needs_upgrade returns False for current version."""
        from fabricgym._config.settings import CURRENT_CONFIG_VERSION

        settings = FabricGymSettings(config_version=CURRENT_CONFIG_VERSION)
        assert settings.needs_upgrade() is False

    def test_needs_upgrade_true_when_outdated(self):
        """Test needs_upgrade returns True for outdated version."""
        settings = FabricGymSettings(config_version=0)
        assert settings.needs_upgrade() is True

    def test_get_version_info(self):
        """Test get_version_info returns correct info."""
        from fabricgym._config.settings import CURRENT_CONFIG_VERSION

        # Outdated config
        settings = FabricGymSettings(config_version=0)
        info = settings.get_version_info()
        assert info["current"] == 0
        assert info["latest"] == CURRENT_CONFIG_VERSION
        assert info["needs_upgrade"] is True

        # Current config
        settings = FabricGymSettings(config_version=CURRENT_CONFIG_VERSION)
        info = settings.get_version_info()
        assert info["current"] == CURRENT_CONFIG_VERSION
        assert info["latest"] == CURRENT_CONFIG_VERSION
        assert info["needs_upgrade"] is False


class TestDeepMerge:
    """I6: recursive deep merge for config overlay."""

    def test_shallow_merge_unchanged(self):
        from fabricgym._config.settings import _deep_merge

        assert _deep_merge({"a": 1}, {"b": 2}) == {"a": 1, "b": 2}

    def test_override_replaces_scalar(self):
        from fabricgym._config.settings import _deep_merge

        assert _deep_merge({"a": 1}, {"a": 2}) == {"a": 2}

    def test_nested_dicts_merged_not_clobbered(self):
        """The one-level .update() would clobber deeply nested keys."""
        from fabricgym._config.settings import _deep_merge

        base = {"hosts": {"host0": {"user": "alice", "port": 22}}}
        override = {"hosts": {"host0": {"user": "bob"}}}
        merged = _deep_merge(base, override)
        assert merged == {"hosts": {"host0": {"user": "bob", "port": 22}}}

    def test_deeply_nested_merge(self):
        from fabricgym._config.settings import _deep_merge

        base = {"a": {"b": {"c": {"d": 1, "e": 2}}}}
        override = {"a": {"b": {"c": {"e": 99}}}}
        merged = _deep_merge(base, override)
        assert merged == {"a": {"b": {"c": {"d": 1, "e": 99}}}}

    def test_dict_replaced_by_non_dict(self):
        from fabricgym._config.settings import _deep_merge

        assert _deep_merge({"a": {"b": 1}}, {"a": "scalar"}) == {"a": "scalar"}

    def test_does_not_mutate_inputs(self):
        from fabricgym._config.settings import _deep_merge

        base = {"a": {"b": 1}}
        override = {"a": {"c": 2}}
        _deep_merge(base, override)
        assert base == {"a": {"b": 1}}
        assert override == {"a": {"c": 2}}


class TestCollectorSettings:
    def test_defaults_are_managed(self):
        t = TelemetrySettings()
        assert t.collector.mode == "managed"
        assert t.collector.config_dir is None
        assert t.collector.container_name == "fabricgym-gnmic"
        assert t.collector.lifecycle == "gated"
        assert t.collector.exporter_url is None

    def test_attached_requires_config_dir(self):
        with pytest.raises(ValidationError, match="config_dir"):
            CollectorSettings(mode="attached")

    def test_attached_with_config_dir_valid(self, tmp_path):
        c = CollectorSettings(mode="attached", config_dir=tmp_path)
        assert c.config_dir == tmp_path

    def test_lifecycle_values_validated(self):
        with pytest.raises(ValidationError):
            CollectorSettings(lifecycle="sometimes")

    def test_collector_block_parses_from_dict(self, tmp_path):
        t = TelemetrySettings(
            collector={"mode": "attached", "config_dir": str(tmp_path), "lifecycle": "always-on"}
        )
        assert t.collector.mode == "attached"
        assert t.collector.lifecycle == "always-on"
