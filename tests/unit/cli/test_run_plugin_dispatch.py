"""Tests for plugin-workload param routing through `fabricgym run`.

Every workload — built-in or third-party plugin — routes its CLI params
into ``Workload.extra[qualified_name]``. The runner reads from there;
``execute_workload`` no longer takes workload-specific kwargs.
"""

from __future__ import annotations

import re

import pytest
from typer.testing import CliRunner

from fabricgym._cli import run as run_module
from fabricgym._cli.run import _map_workload_params
from fabricgym._domain.workloads.registry import (
    WorkloadCapability,
    WorkloadCategory,
    WorkloadDefinition,
    WorkloadParam,
    default_registry,
)


@pytest.fixture
def fake_plugin_defn():
    """A WorkloadDefinition for a fake third-party plugin."""

    class FakeRunner:
        def run(self, workload, topology):  # pragma: no cover - never called
            raise AssertionError("FakeRunner.run should not be called in this test")

    return WorkloadDefinition(
        vendor="testvendor",
        name="fakeplug",
        description="test plugin",
        provides=[WorkloadCapability(category=WorkloadCategory.BANDWIDTH)],
        params=[
            WorkloadParam(name="alpha", type=str, default="hi", help="example"),
            WorkloadParam(name="beta", type=int, default=42, help="example"),
        ],
        runner_factory=lambda ctx: FakeRunner(),
        requires_topology=False,
    )


def test_map_workload_params_packs_plugin_params_under_qualified_name(fake_plugin_defn):
    """For plugin (non-built-in) workloads, _map_workload_params should pack
    every workload-specific param into a single 'extra' kwarg keyed by the
    plugin's qualified name."""
    result = _map_workload_params(fake_plugin_defn, {"alpha": "world", "beta": 7})
    assert result == {"extra": {"testvendor.fakeplug": {"alpha": "world", "beta": 7}}}


def test_map_workload_params_packs_traffic_into_extra():
    """traffic is a built-in that follows the same plugin pattern as
    third-party workloads — its CLI params route through Workload.extra
    keyed by the qualified plugin name."""

    # Minimal stand-ins for built-in defns — only .name is read.
    class _Defn:
        def __init__(self, vendor: str, name: str) -> None:
            self.name = name
            self.qualified_name = f"{vendor}.{name}"

    mapped = _map_workload_params(_Defn("fabricgym", "traffic"), {"duration": 5, "parallel": 2})
    assert mapped == {"extra": {"fabricgym.traffic": {"duration": 5, "parallel": 2}}}


def test_a_bool_workload_param_is_a_toggle_flag(monkeypatch):
    """Bool WorkloadParams become `--flag/--no-flag` toggles, not string-valued
    options that require users to type 'true'/'false'; a str param stays a str."""
    captured: dict = {}
    monkeypatch.setattr(
        "fabricgym._cli.run_execution.execute_workload", lambda **kw: captured.update(kw)
    )
    defn = WorkloadDefinition(
        vendor="testvendor",
        name="fakeplug",
        description="test plugin",
        provides=[WorkloadCapability(category=WorkloadCategory.BANDWIDTH)],
        params=[
            WorkloadParam(name="enable_thing", type=bool, default=False, help="toggle thing"),
            WorkloadParam(name="other", type=str, default="x", help="other"),
        ],
        runner_factory=lambda ctx: None,  # not used
        requires_topology=False,
    )
    saved_workloads = dict(default_registry._workloads)
    try:
        default_registry.clear()
        default_registry.discover_plugins()
        default_registry.register(defn)
        app = run_module.build_run_app()
        runner = CliRunner()

        help_text = runner.invoke(app, ["fakeplug", "--help"], env={"COLUMNS": "200"}).output
        assert "--enable-thing" in help_text and "--no-enable-thing" in help_text

        result = runner.invoke(app, ["fakeplug", "--other", "7"])
        assert result.exit_code == 0, result.output
        assert captured["extra"] == {"testvendor.fakeplug": {"enable_thing": False, "other": "7"}}
    finally:
        default_registry._workloads.clear()
        default_registry._workloads.update(saved_workloads)


def test_run_invokes_plugin_with_bool_flag_passes_real_bool(monkeypatch):
    """End-to-end: passing `--enable-thing` from the CLI should arrive at
    execute_workload as a Python True, not the string 'true'."""
    captured: dict = {}

    def fake_execute(**kwargs):
        captured["execute_kwargs"] = kwargs

    monkeypatch.setattr("fabricgym._cli.run_execution.execute_workload", fake_execute)

    class FakeRunner:
        def run(self, workload, topology):  # pragma: no cover
            raise AssertionError("not called")

    defn = WorkloadDefinition(
        vendor="testvendor",
        name="boolplug",
        description="test plugin with bool param",
        provides=[WorkloadCapability(category=WorkloadCategory.BANDWIDTH)],
        params=[
            WorkloadParam(name="enabled", type=bool, default=False, help="toggle"),
        ],
        runner_factory=lambda ctx: FakeRunner(),
        requires_topology=False,
    )

    saved_workloads = dict(default_registry._workloads)
    try:
        default_registry.clear()
        default_registry.discover_plugins()
        default_registry.register(defn)

        runner = CliRunner()
        result = runner.invoke(run_module.build_run_app(), ["boolplug", "--enabled"])
        assert result.exit_code == 0, result.output
        assert captured["execute_kwargs"]["extra"] == {"testvendor.boolplug": {"enabled": True}}
        # And the negation form
        captured.clear()
        result = runner.invoke(run_module.build_run_app(), ["boolplug", "--no-enabled"])
        assert result.exit_code == 0, result.output
        assert captured["execute_kwargs"]["extra"] == {"testvendor.boolplug": {"enabled": False}}
    finally:
        default_registry._workloads.clear()
        default_registry._workloads.update(saved_workloads)


def _register_dict_param_plugin():
    """Register a fake plugin with a single dict-typed WorkloadParam and force
    CLI rediscovery. Returns the saved registry/cache state for restoration."""
    captured: dict = {}

    def fake_execute(**kwargs):
        captured["execute_kwargs"] = kwargs

    class FakeRunner:
        def run(self, workload, topology):  # pragma: no cover - never called
            raise AssertionError("FakeRunner.run should not be called in this test")

    defn = WorkloadDefinition(
        vendor="testvendor",
        name="dictplug",
        description="test plugin with dict param",
        provides=[WorkloadCapability(category=WorkloadCategory.BANDWIDTH)],
        params=[
            WorkloadParam(name="params", type=dict, default=..., help="mapping param"),
        ],
        runner_factory=lambda ctx: FakeRunner(),
        requires_topology=False,
    )

    saved_workloads = dict(default_registry._workloads)

    default_registry.clear()
    default_registry.discover_plugins()
    default_registry.register(defn)

    saved_state = saved_workloads
    return defn, captured, fake_execute, saved_state


def _restore_registry_state(saved_state):
    saved_workloads = saved_state
    default_registry._workloads.clear()
    default_registry._workloads.update(saved_workloads)


def test_dict_param_loads_yaml_mapping(tmp_path, monkeypatch):
    """A `WorkloadParam(type=dict)` should render as a CLI option that takes
    a YAML file path, and the plugin should receive the parsed mapping."""
    params_file = tmp_path / "params.yaml"
    params_file.write_text("collective: all_reduce\nsizes: [1024, 2048]\n")

    _defn, captured, fake_execute, saved_state = _register_dict_param_plugin()
    monkeypatch.setattr("fabricgym._cli.run_execution.execute_workload", fake_execute)
    try:
        runner = CliRunner()
        result = runner.invoke(
            run_module.build_run_app(), ["dictplug", "--params", str(params_file)]
        )
        assert result.exit_code == 0, result.output
        assert captured["execute_kwargs"]["extra"] == {
            "testvendor.dictplug": {"params": {"collective": "all_reduce", "sizes": [1024, 2048]}}
        }
    finally:
        _restore_registry_state(saved_state)


def test_dict_param_rejects_non_mapping(tmp_path, monkeypatch):
    """A YAML file that parses to something other than a mapping (e.g. a
    list) must be rejected as a usage error naming the file and 'mapping'."""
    params_file = tmp_path / "params.yaml"
    params_file.write_text("- just\n- a\n- list\n")

    _defn, captured, fake_execute, saved_state = _register_dict_param_plugin()
    monkeypatch.setattr("fabricgym._cli.run_execution.execute_workload", fake_execute)
    try:
        runner = CliRunner()
        result = runner.invoke(
            run_module.build_run_app(), ["dictplug", "--params", str(params_file)]
        )
        assert result.exit_code != 0
        # The Rich error panel word-wraps long paths, so match the filename
        # rather than the full (long, tmp-dir-prefixed) absolute path.
        assert params_file.name in result.output
        assert "mapping" in result.output
    finally:
        _restore_registry_state(saved_state)


def test_dict_param_rejects_missing_file(tmp_path, monkeypatch):
    """A nonexistent params-file path must be a usage error, not a crash."""
    missing_file = tmp_path / "does-not-exist.yaml"

    _defn, captured, fake_execute, saved_state = _register_dict_param_plugin()
    monkeypatch.setattr("fabricgym._cli.run_execution.execute_workload", fake_execute)
    try:
        runner = CliRunner()
        result = runner.invoke(
            run_module.build_run_app(), ["dictplug", "--params", str(missing_file)]
        )
        assert result.exit_code != 0
        # Typer/Rich renders this error inside a bordered panel that word-wraps
        # at a fixed console width. A long enough tmp path (e.g. CI's
        # /tmp/pytest-of-root/pytest-N/...) can wrap mid-filename, splitting it
        # across a border character and a newline. Strip whitespace and
        # box-drawing border chars before checking so the assertion doesn't
        # depend on where the wrap happened to land.
        dewrapped = re.sub(r"[\s│╭╮╰╯─]+", "", result.output)
        assert missing_file.name in dewrapped
    finally:
        _restore_registry_state(saved_state)


def test_run_plugin_load_failure_surfaces_real_error_not_no_such_command():
    """A workload plugin whose entry point failed to load should still get a
    subcommand registered under its name — one that fails with the actual
    load error, instead of Click reporting 'No such command'."""
    saved_workloads = dict(default_registry._workloads)
    saved_failures = dict(default_registry.load_failures)
    try:
        default_registry.clear()
        default_registry.discover_plugins()
        default_registry.load_failures["custom_bench"] = (
            "ImportError: no module named 'custom_bench_sdk'"
        )

        runner = CliRunner()
        result = runner.invoke(run_module.build_run_app(), ["custom_bench"])
        assert result.exit_code != 0
        assert "No such command" not in result.output
        assert "custom_bench" in result.output
        assert "no module named" in result.output
    finally:
        default_registry._workloads.clear()
        default_registry._workloads.update(saved_workloads)
        default_registry.load_failures.clear()
        default_registry.load_failures.update(saved_failures)


def test_run_plugin_load_failure_stub_accepts_arbitrary_args_and_options():
    """A user re-running their previous working command line against a
    now-broken plugin — with its own flags like --topology/--duration —
    must still see the load error, not Click's 'No such option'. The stub
    has to swallow any invocation shape so the callback always runs."""
    saved_workloads = dict(default_registry._workloads)
    saved_failures = dict(default_registry.load_failures)
    try:
        default_registry.clear()
        default_registry.discover_plugins()
        default_registry.load_failures["custom_bench"] = (
            "ImportError: no module named 'custom_bench_sdk'"
        )

        runner = CliRunner()
        result = runner.invoke(
            run_module.build_run_app(),
            ["custom_bench", "--topology", "x.yaml", "--duration", "30"],
        )
        assert result.exit_code != 0
        assert "No such option" not in result.output
        assert "custom_bench" in result.output
        assert "no module named" in result.output
    finally:
        default_registry._workloads.clear()
        default_registry._workloads.update(saved_workloads)
        default_registry.load_failures.clear()
        default_registry.load_failures.update(saved_failures)


def test_run_invokes_plugin_workload_with_extra_packed(monkeypatch, fake_plugin_defn):
    """End-to-end through `fabricgym run <plugin>`: the plugin's CLI flags
    should arrive at execute_workload packed under
    extra={qualified_name: {param: value}}."""
    captured: dict = {}

    def fake_execute(**kwargs):
        captured["execute_kwargs"] = kwargs

    monkeypatch.setattr("fabricgym._cli.run_execution.execute_workload", fake_execute)

    # Register the fake plugin and force the CLI to rediscover.
    # Save / restore registry state so we don't pollute other tests.
    saved_workloads = dict(default_registry._workloads)
    try:
        default_registry.clear()
        default_registry.discover_plugins()
        default_registry.register(fake_plugin_defn)

        runner = CliRunner()
        result = runner.invoke(
            run_module.build_run_app(), ["fakeplug", "--alpha", "world", "--beta", "7"]
        )
        assert result.exit_code == 0, result.output
        assert "extra" in captured["execute_kwargs"]
        assert captured["execute_kwargs"]["extra"] == {
            "testvendor.fakeplug": {"alpha": "world", "beta": 7}
        }
    finally:
        default_registry._workloads.clear()
        default_registry._workloads.update(saved_workloads)
