"""Tests for workload subcommands under 'fabricgym run'."""

import re

import pytest
from typer.testing import CliRunner

from fabricgym._cli.main import app

runner = CliRunner()


class TestRunSubcommands:
    def test_run_help_lists_workloads(self):
        """fabricgym run --help should list workload subcommands."""
        result = runner.invoke(app, ["run", "--help"])
        assert result.exit_code == 0
        assert "traffic" in result.output
        assert "connectivity" in result.output

    def test_a_workload_also_runs_by_its_qualified_name_unlisted(self):
        """fabricgym.traffic is the same command as traffic, and run --help lists
        each workload once."""
        short = runner.invoke(app, ["run", "traffic", "--help"])
        qualified = runner.invoke(app, ["run", "fabricgym.traffic", "--help"])
        assert qualified.exit_code == 0, qualified.output
        assert "fabricgym run fabricgym.traffic [OPTIONS]" in qualified.output
        flags = lambda out: set(re.findall(r"--[a-z][a-z0-9-]*", out))  # noqa: E731
        assert flags(qualified.output) == flags(short.output) and "--duration" in flags(
            short.output
        )
        listing = runner.invoke(app, ["run", "--help"]).output
        assert "fabricgym.traffic" not in listing and "traffic" in listing

    def test_run_traffic_help_shows_duration(self):
        """fabricgym run traffic --help should show --duration."""
        result = runner.invoke(app, ["run", "traffic", "--help"])
        assert result.exit_code == 0
        assert "duration" in result.output.lower()
        assert "parallel" in result.output.lower()

    def test_a_missing_topology_is_a_usage_error(self, monkeypatch):
        """click 8.3 takes an explicit default=None as a default, which satisfied
        required=True: the run got past parsing with no topology at all."""
        from fabricgym._cli import run_execution

        reached = []
        monkeypatch.setattr(run_execution, "execute_workload", lambda **kw: reached.append(kw))
        result = runner.invoke(app, ["run", "traffic", "--duration", "1"])
        assert result.exit_code == 2, result.output
        assert "Missing option" in result.output and "--topology" in result.output
        assert reached == []

    def test_there_is_no_option_to_run_without_telemetry(self):
        """--no-telemetry was retired: a run always has telemetry."""
        help_result = runner.invoke(app, ["run", "traffic", "--help"])
        assert help_result.exit_code == 0
        assert "--no-telemetry" not in help_result.output
        result = runner.invoke(app, ["run", "traffic", "-t", "x", "--no-telemetry"])
        assert result.exit_code == 2
        assert "No such option" in result.output

    def test_shared_args_present_on_all_workloads(self):
        """All workload subcommands should have shared args like --topology."""
        for workload_name in ["traffic", "connectivity"]:
            result = runner.invoke(app, ["run", workload_name, "--help"])
            assert "topology" in result.output.lower(), f"{workload_name} missing --topology"
            assert "tags" in result.output.lower(), f"{workload_name} missing --tags"

    @pytest.mark.parametrize("workload_name", ["traffic", "connectivity"])
    def test_shared_overrides_hide_message_sizes(self, workload_name):
        """traffic and connectivity --help do NOT show --message-sizes (hidden via override)."""
        result = runner.invoke(app, ["run", workload_name, "--help"])
        assert result.exit_code == 0
        assert "--message-sizes" not in result.output

    def test_run_traffic_help_shows_patterns_and_sizes(self):
        result = runner.invoke(app, ["run", "traffic", "--help"])
        assert result.exit_code == 0, result.output
        for flag in ("--pattern", "--sizes", "--duration", "--parallel", "--udp", "--rate"):
            assert flag in result.output
        assert "all-to-all" in result.output


def test_fabricgym_run_traffic_has_credentials_option():
    result = runner.invoke(app, ["run", "traffic", "--help"])
    assert result.exit_code == 0
    assert "--credentials" in result.output


def test_a_shared_override_default_replaces_the_options_default():
    import dataclasses

    from fabricgym._cli.run import _shared_params
    from fabricgym._domain.workloads.registry import ParamOverride, default_registry

    default_registry.discover_plugins()
    base = default_registry.get("traffic")

    def defaults(overrides):
        defn = dataclasses.replace(base, shared_overrides=overrides)
        return {p.name: p.default for p in _shared_params(defn)}

    plain = defaults({})
    # No default at all, not None: a default would satisfy a required --topology.
    assert not isinstance(plain["topology"], str) and plain["topology"] is not None
    assert plain["message_sizes"] == "256"
    chosen = defaults(
        {
            "topology": ParamOverride(default="lab1"),
            "message_sizes": ParamOverride(default="64,128"),
        }
    )
    assert chosen["topology"] == "lab1" and chosen["message_sizes"] == "64,128"


def test_a_workload_hiding_message_sizes_owns_its_sizes():
    """The run is then named from the sizes it swept, not the shared option's
    unused 256 MB default."""
    from fabricgym._cli.run import _owns_message_sizes
    from fabricgym._domain.workloads.registry import WorkloadDefinition, default_registry

    default_registry.discover_plugins()
    assert _owns_message_sizes(default_registry.get("traffic")) is True
    assert _owns_message_sizes(default_registry.get("connectivity")) is True

    keeps_sizes = WorkloadDefinition(
        vendor="acme",
        name="keepsizes",
        description="A workload that leaves the shared --message-sizes alone.",
        provides=[],
        params=[],
        runner_factory=lambda ctx: None,  # type: ignore[arg-type,return-value]
    )
    assert _owns_message_sizes(keeps_sizes) is False


def test_a_workload_run_with_no_arguments_prints_its_help_and_exits_2():
    """typer's no_args_is_help: the help, then the usage-error exit code (user, 2026-11-02).

    The command printed its help and exited 0 when it was a hand-built click command.
    """
    from fabricgym._cli.run import run_app

    result = CliRunner().invoke(run_app, ["traffic"])
    assert result.exit_code == 2, result.output
    assert "Usage:" in result.output and "--topology" in result.output
    assert "Missing option" not in result.output
