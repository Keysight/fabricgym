"""
FabricGym configuration settings.

Loads configuration from:
1. config/fabricgym.yaml (global defaults, checked in)
2. config/fabricgym.local.yaml (user overrides, gitignored)

Supports per-host SSH configuration and validates required settings early.
"""

from pathlib import Path
from typing import Any, Dict, Literal, Optional

import structlog
import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings

from fabricgym._utils.tty import stdin_is_terminal

logger = structlog.get_logger(__name__)

# Current config schema version - increment when adding new settings
CURRENT_CONFIG_VERSION = 1


class CollectorSettings(BaseModel):
    """gNMI collector lifecycle configuration.

    mode "managed" (default): FabricGym creates and destroys the gnmic
    container itself (docker run -v). mode "attached": FabricGym attaches to a
    pre-provisioned collector (see telemetry/attached/README.md), regenerating
    its config into ``config_dir`` (a directory bind-mounted into the collector
    at creation time) and restarting the container by name. Required where
    container creation is impossible — e.g. inside docker-sonic-mgmt, whose
    docker CLI addresses the host daemon, so ``docker run -v`` mount sources
    resolve on the wrong filesystem.

    Since: v1.0.0
    """

    mode: Literal["managed", "attached"] = Field(
        default="managed",
        description=(
            "'managed' creates and removes the gnmic container itself; 'attached' "
            "drives a pre-provisioned collector and never creates one. The other "
            "fields apply only to 'attached'."
        ),
    )
    config_dir: Path | None = Field(
        default=None,
        description=(
            "Host directory bind-mounted into the attached collector, which reads "
            "gnmic.yaml from it; FabricGym writes the config and mTLS material here. "
            "Required when mode is 'attached'."
        ),
    )
    container_name: str = Field(
        default="fabricgym-gnmic",
        description="Name of the attached collector container, which FabricGym restarts and stops by name.",
    )
    lifecycle: Literal["gated", "always-on"] = Field(
        default="gated",
        description=(
            "'gated' stops the attached collector at session teardown, so gNMI "
            "subscriptions exist only while FabricGym uses them; 'always-on' leaves it running."
        ),
    )
    exporter_url: str | None = Field(
        default=None,
        description=(
            "The collector's own metrics endpoint, polled after a restart until fresh "
            "samples appear. None means http://localhost:9116/metrics, which is wrong "
            "where localhost is not the collector's host (inside docker-sonic-mgmt)."
        ),
    )

    @model_validator(mode="after")
    def attached_requires_config_dir(self) -> "CollectorSettings":
        """Reject ``mode: attached`` without a ``config_dir``."""
        if self.mode == "attached" and self.config_dir is None:
            raise ValueError("collector.mode 'attached' requires collector.config_dir")
        return self


class OtelSinkSettings(BaseModel):
    """One external sink: an exporter in the pinned collector image, fed from the spool.

    Configuration, not code. ``config`` is passed to the exporter verbatim;
    secrets reach it only through ``env``, which maps container environment
    variables to ``<credential entry>.<field>``. Design:
    https://keysight.github.io/fabricgym/contributing/design/otel-collection.html#sinks"""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    exporter: str = Field(pattern=r"^[a-z0-9_]+$")
    signals: list[Literal["metrics", "logs", "traces"]] = Field(min_length=1)
    preflight: str
    schema_check: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    config: dict[str, Any] = Field(default_factory=dict)

    @field_validator("signals")
    @classmethod
    def signals_unique(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("signals must not repeat")
        return v

    @field_validator("preflight")
    @classmethod
    def preflight_is_host_port(cls, v: str) -> str:
        host, sep, port = v.rpartition(":")
        if not sep or not host or not port.isdigit() or not 1 <= int(port) <= 65535:
            raise ValueError("preflight must be host:port")
        return v

    @field_validator("schema_check")
    @classmethod
    def schema_check_is_http(cls, v: str | None) -> str | None:
        if v is not None and not v.startswith(("http://", "https://")):
            raise ValueError("schema_check must be an http(s) URL")
        return v

    @field_validator("env")
    @classmethod
    def env_refs_are_credential_fields(cls, v: dict[str, str]) -> dict[str, str]:
        import re

        for var, ref in v.items():
            if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", var):
                raise ValueError(f"env var name must be UPPER_SNAKE: {var!r}")
            if not re.fullmatch(r"[^.\s]+\.[a-z_]+", ref):
                raise ValueError(
                    f"env {var} must reference '<credential entry>.<field>', got {ref!r}"
                )
        return v


class OtelSettings(BaseModel):
    """Per-run OTLP collector settings (https://keysight.github.io/fabricgym/contributing/design/otel-collection.html).

    What ``trials.run(otel=True, settings=...)`` takes when there is no
    installation to read them from.

    Since: v1.0.0
    """

    model_config = ConfigDict(extra="forbid")

    roll_interval_s: float = Field(5.0, gt=0)
    """Seconds between rolls of the spooled telemetry into a new Parquet part."""
    sink_drain_timeout_s: float = Field(30.0, ge=0)
    """Seconds the run waits at its end for the sinks to drain what they were fed."""
    sync_timeout_s: float = Field(60.0, gt=0)
    """Default seconds ``sync`` waits for everything emitted so far to be readable."""
    start_timeout_s: float = Field(30.0, gt=0)
    """Seconds the collector has to report healthy before the run fails."""
    sinks: list[OtelSinkSettings] = Field(default_factory=list)
    """External sinks the collected telemetry is also sent to; names must be unique."""

    @field_validator("sinks")
    @classmethod
    def sink_names_unique(cls, v: list[OtelSinkSettings]) -> list[OtelSinkSettings]:
        """Reject two sinks sharing a name."""
        names = [s.name for s in v]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"duplicate sink names: {dupes}")
        return v


class HostConfig(BaseModel):
    """Configuration for a specific host."""

    user: Optional[str] = None
    alias: Optional[str] = None
    key_file: Optional[str] = None

    def get_ssh_target(self, hostname: str) -> str:
        """
        Get SSH connection string.

        Args:
            hostname: Hostname to connect to

        Returns:
            SSH connection string (e.g., "user@hostname" or just "hostname")
        """
        if self.user:
            return f"{self.user}@{hostname}"
        return hostname


class TelemetrySettings(BaseModel):
    """Telemetry configuration."""

    prometheus_url: str = "http://localhost:9090"
    fabricgym_exporter_port: int = Field(9108, ge=1024, le=65535)
    scrape_interval_sec: int = Field(
        1,
        ge=1,
        le=60,
        description=(
            "How often Prometheus scrapes a Subscribe-mode gnmic collector, in seconds; it is also "
            "the finest resolution the run's exported timeseries can have. The polling exporter "
            "(Get-only targets such as sonic-vs) is always scraped every 15 s."
        ),
    )
    gnmi_stream_mode: Literal["on-change", "sample"] = Field(
        "on-change",
        description=(
            "Stream mode of every gnmic Subscribe subscription. 'on-change' delivers each "
            "counter update as the device publishes it; 'sample' asks for a snapshot at each "
            "sample interval, which some builds serve from a stale cache (one SONiC build "
            "repeated a queue's values for minutes while its counters changed every 200 ms)."
        ),
    )
    watermark_poll_interval_s: float = Field(
        60.0,
        ge=0,
        description=(
            "The switches' buffer-watermark poll interval, in seconds (on SONiC the "
            "QUEUE_WATERMARK_STAT flex counter, 60 s by default). The watermarks are reset on "
            "read, so each sample is the peak of the interval before it and the interval "
            "covering the workload's end is published up to this long after it. The export "
            "reads the watermark counters this far past the end, and a run whose switches "
            "report a watermark waits until then before exporting. 0 turns both off and loses "
            "that last interval's peak."
        ),
    )
    collector: CollectorSettings = Field(default_factory=CollectorSettings)
    otel: OtelSettings = Field(default_factory=OtelSettings)

    @field_validator("prometheus_url")
    @classmethod
    def url_must_be_valid(cls, v: str) -> str:
        """Validate URL format."""
        if not v.startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")
        return v.rstrip("/")

    def get_port_env(self) -> dict[str, str]:
        """Return env var dict for docker-compose port substitution."""
        return {
            "FABRICGYM_EXPORTER_PORT": str(self.fabricgym_exporter_port),
        }

    def get_port_map(self) -> dict[str, int]:
        """Return service-name to port mapping for port conflict checks."""
        return {
            "fabricgym_exporter": self.fabricgym_exporter_port,
        }


class ResultsSettings(BaseModel):
    """Results storage configuration."""

    base_dir: str = "results"
    """The results root (``runs/``, ``reports/``, ``experiments/`` and the rest), relative
    to the workspace; ``FABRICGYM_RESULTS_ROOT`` overrides it."""


class ReportingSettings(BaseModel):
    """Report generation defaults."""

    default_report: str | None = None
    """Report id `fabricgym run --generate-report` renders, unless
    `--report` names another. Core has no default: when this is unset and no
    `--report` is given, `--generate-report` stops before the workload runs
    and lists the installed report ids. A report id rather than an import path: the
    report is resolved through the `fabricgym.reports` entry-point group,
    so an installed package's report can be made the default here without
    core knowing it exists."""


class WorkloadDefaults(BaseModel):
    """Default workload parameters."""

    message_sizes_mb: list[float] = Field(default=[256])
    repetitions: int = Field(default=1, ge=1)
    quiet: bool = False
    progress: Literal["auto", "bar", "log", "off"] = Field(default="auto")


class ContainerlabSettings(BaseModel):
    """Containerlab behavior settings."""

    cleanup_after_run: bool = True


class FabricGymSettings(BaseSettings):
    """
    FabricGym global settings.

    Loads from config/fabricgym.yaml and config/fabricgym.local.yaml.

    Example:
        >>> settings = get_settings()
        >>> host_config = settings.get_host("host0.example.com")
        >>> ssh_target = host_config.get_ssh_target("host0.example.com")
        >>> print(ssh_target)  # "user@host0.example.com"
    """

    config_version: int = Field(default=1, description="Config schema version")
    telemetry: TelemetrySettings = Field(default_factory=TelemetrySettings)
    results: ResultsSettings = Field(default_factory=ResultsSettings)
    reporting: ReportingSettings = Field(default_factory=ReportingSettings)
    workload_defaults: WorkloadDefaults = Field(default_factory=WorkloadDefaults)
    containerlab: ContainerlabSettings = Field(default_factory=ContainerlabSettings)
    hosts: Dict[str, HostConfig] = Field(default_factory=dict)
    credentials_file: Optional[str] = None

    model_config = {
        "env_prefix": "FABRICGYM_",
        "env_nested_delimiter": "__",
    }

    def get_host(self, hostname: str) -> HostConfig:
        """
        Get configuration for a host.

        Args:
            hostname: Hostname to look up

        Returns:
            HostConfig (may be empty if not configured)
        """
        return self.hosts.get(hostname, HostConfig())

    def is_host_configured(self, hostname: str) -> bool:
        """
        Check if host has any configuration.

        Args:
            hostname: Hostname to check

        Returns:
            True if host is in config
        """
        return hostname in self.hosts

    def get_ssh_target(self, hostname: str, require_user: bool = False) -> str:
        """
        Get SSH connection string for a host.

        Args:
            hostname: Hostname to connect to
            require_user: Raise error if user not configured

        Returns:
            SSH connection string

        Raises:
            ValueError: If require_user=True and user not configured
        """
        host_config = self.get_host(hostname)

        if require_user and not host_config.user:
            raise ValueError(
                f"SSH user not configured for host: {hostname}\n"
                f"Please set in config/fabricgym.local.yaml:\n"
                f"  hosts:\n"
                f"    {hostname}:\n"
                f"      user: <your-username>"
            )

        return host_config.get_ssh_target(hostname)

    def needs_upgrade(self) -> bool:
        """Check if config needs upgrade to current version."""
        return self.config_version < CURRENT_CONFIG_VERSION

    def get_version_info(self) -> dict:
        """Get version information for display."""
        return {
            "current": self.config_version,
            "latest": CURRENT_CONFIG_VERSION,
            "needs_upgrade": self.needs_upgrade(),
        }


class ConfigError(Exception):
    """Configuration error."""

    pass


class SettingsFileError(ConfigError):
    """A settings file is not YAML, or holds a key or value the settings refuse.

    The message is one line: each problem with its file, its dotted location
    and what to do about it. The CLI prints it in place of a traceback."""


_ENVIRONMENT = "the FABRICGYM_* environment variables"


def _holds(data: Any, loc: tuple[int | str, ...]) -> bool:
    """Whether ``data`` has a value at ``loc``."""
    for part in loc:
        if isinstance(data, dict) and part in data:
            data = data[part]
        elif isinstance(data, list) and isinstance(part, int) and 0 <= part < len(data):
            data = data[part]
        else:
            return False
    return True


def _settings_file_error(
    exc: ValidationError, sources: list[tuple[Path, dict[str, Any]]]
) -> SettingsFileError:
    """One line for every error in ``exc``, each naming the file it came from.

    ``sources`` are the files in load order. A file's value outranks the
    environment's and a later file's outranks an earlier one's, so the error
    belongs to the last file that holds its location, and to the environment
    when none does."""
    problems = []
    for err in exc.errors():
        loc = tuple(err["loc"])
        where = ".".join(str(part) for part in loc) or "(top level)"
        holders = [str(path) for path, data in sources if loc and _holds(data, loc)]
        origin = holders[-1] if holders else _ENVIRONMENT
        if err["type"] == "extra_forbidden":
            problems.append(f"unknown key '{where}' in {origin}: remove it")
        else:
            reason = " ".join(str(err["msg"]).split())
            problems.append(f"invalid value for '{where}' in {origin}: {reason}; fix or remove it")
    return SettingsFileError("invalid settings: " + "; ".join(problems))


def _load_yaml(path: Path) -> dict[str, Any]:
    """A settings file's mapping (empty for an empty file)."""
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as exc:
        reason = " ".join(str(exc).split())
        raise SettingsFileError(f"invalid settings: {path} is not valid YAML: {reason}") from exc
    if not isinstance(data, dict):
        raise SettingsFileError(
            f"invalid settings: {path} must hold a mapping of settings, not {type(data).__name__}"
        )
    return data


class ConfigValidator:
    """
    Validates configuration and prompts for missing values.

    Handles interactive creation of local config file.
    """

    def __init__(self, settings: FabricGymSettings, repo_root: Path):
        self.settings = settings
        self.repo_root = repo_root
        self.local_config_path = repo_root / "config" / "fabricgym.local.yaml"

    def validate_host_access(self, hostname: str, require_user: bool = True) -> None:
        """
        Validate that host is configured for SSH access.

        Args:
            hostname: Hostname that will be accessed
            require_user: Whether username is required

        Raises:
            ConfigError: If not configured and cannot prompt
        """
        if not require_user:
            return

        host_config = self.settings.get_host(hostname)

        if not host_config.user:
            # Missing user - try to prompt (will fail in non-interactive)
            self._prompt_for_host_config(hostname)

    def _is_interactive(self) -> bool:
        """
        Check if running in interactive terminal.

        Only stdin matters: a prompt is read from stdin, and stdout may be
        piped (`... | tee log`) while a person still answers at the terminal.

        Also returns True if FABRICGYM_INTERACTIVE env var is set. That override
        forces `input()` even with no terminal, so on a pipe that stays open it
        can hang; it exists for tests and wrapper ttys only.
        """
        # Check environment variable override
        import os

        if os.environ.get("FABRICGYM_INTERACTIVE", "").lower() in ("1", "true", "yes"):
            return True

        # Standard TTY check
        try:
            return stdin_is_terminal()
        except Exception:
            return False

    def _prompt_for_host_config(self, hostname: str) -> None:
        """
        Interactively prompt for host configuration.

        Args:
            hostname: Hostname to configure

        Raises:
            ConfigError: If cannot prompt or user cancels
        """
        if not self._is_interactive():
            raise ConfigError(
                f"no SSH user for {hostname}: set it in config/fabricgym.local.yaml "
                "or pass user@host"
            )
        try:
            print(f"\n[FabricGym Config] SSH user not configured for: {hostname}")
            print("Please provide your SSH username for this host.\n")

            username = input(f"SSH username for {hostname}: ").strip()

            if not username:
                raise ConfigError("Username is required")

            # Create or update local config
            self._save_host_config(hostname, username)

            print(f"\n✓ Saved to {self.local_config_path}")
            print("  You can edit this file to add more hosts or change settings.\n")

            # Update in-memory settings and force reload of global singleton
            self.settings.hosts[hostname] = HostConfig(user=username)
            global _settings
            _settings = None  # Force reload on next get_settings() call

        except (EOFError, OSError, IOError) as e:
            # Not interactive or input failed
            raise ConfigError(
                f"SSH user not configured for host: {hostname}\n\n"
                f"Configure interactively:\n"
                f"  fabricgym config --add-host {hostname}\n\n"
                f"Or edit config/fabricgym.local.yaml manually:\n\n"
                f"  hosts:\n"
                f"    {hostname}:\n"
                f"      user: <your-username>\n\n"
                f"Or copy from example:\n"
                f"  fabricgym config --init"
            ) from e

    def _save_host_config(self, hostname: str, username: str) -> None:
        """
        Save host configuration to local config file.

        Args:
            hostname: Hostname to configure
            username: SSH username
        """
        # Load existing local config if present
        if self.local_config_path.exists():
            with open(self.local_config_path) as f:
                local_config = yaml.safe_load(f) or {}
        else:
            local_config = {}

        # Add host config
        if "hosts" not in local_config:
            local_config["hosts"] = {}

        local_config["hosts"][hostname] = {"user": username}

        # Save back to file
        self.local_config_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.local_config_path, "w") as f:
            yaml.dump(local_config, f, default_flow_style=False, sort_keys=False)


# Global settings instance
def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge *override* into *base* and return a new dict.

    Nested dicts are merged key-by-key; non-dict values in *override* replace
    the corresponding value in *base*. Handles arbitrary nesting depth,
    unlike a one-level ``.update()`` which would clobber deeper dicts.
    """
    merged = dict(base)
    for key, value in override.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


_settings: Optional[FabricGymSettings] = None


def workspace_config_dir() -> Path:
    """The ``config/`` directory of the installation's workspace.

    Raises:
        NoInstallationError: There is no installation.
    """
    from fabricgym._config.installation.api import current

    return current().workspace / "config"


def get_settings(reload: bool = False) -> FabricGymSettings:
    """
    Get global settings instance (singleton).

    Loads from the installation's workspace:
    1. config/fabricgym.yaml (defaults)
    2. config/fabricgym.local.yaml (user overrides)

    Args:
        reload: Force reload from files

    Returns:
        FabricGymSettings instance

    Raises:
        NoInstallationError: There is no installation to load from.
        SettingsFileError: A settings file is not YAML, or the settings refuse
            one of its keys or values.
    """
    global _settings

    if _settings is not None and not reload:
        return _settings

    config_dir = workspace_config_dir()
    global_config = config_dir / "fabricgym.yaml"
    local_config = config_dir / "fabricgym.local.yaml"

    # The defaults, then the local overrides on top.
    sources: list[tuple[Path, dict[str, Any]]] = []
    config_data: dict[str, Any] = {}
    for path in (global_config, local_config):
        if path.exists():
            data = _load_yaml(path)
            sources.append((path, data))
            config_data = _deep_merge(config_data, data)
            logger.debug("loaded_config", path=str(path))

    try:
        _settings = FabricGymSettings(**config_data)
    except ValidationError as exc:
        raise _settings_file_error(exc, sources) from exc

    return _settings


def get_validator() -> ConfigValidator:
    """
    Get config validator for interactive prompts.

    Returns:
        ConfigValidator instance
    """
    settings = get_settings()

    return ConfigValidator(settings, workspace_config_dir().parent)


def require_host_user(hostname: str) -> str:
    """
    Require SSH user for a host (validates and prompts if needed).

    Args:
        hostname: Hostname that will be accessed

    Returns:
        SSH username

    Raises:
        ConfigError: If user not configured and non-interactive
    """
    validator = get_validator()
    validator.validate_host_access(hostname, require_user=True)

    settings = get_settings(reload=True)  # Reload after potential prompt
    user = settings.get_host(hostname).user
    if user is None:
        raise ConfigError(f"User not configured for host {hostname}")
    return user
