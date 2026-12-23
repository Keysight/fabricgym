"""Tests for environment capture (A3: moved out of domain validator)."""

from __future__ import annotations

import subprocess
from unittest.mock import patch

import pytest

from fabricgym._domain.schemas_v3 import PluginPackage
from fabricgym._infrastructure import environment as env_mod
from fabricgym._infrastructure.environment import capture_environment


@pytest.mark.unit
class TestCaptureEnvironment:
    def test_returns_populated_info_when_tools_present(self) -> None:
        """Docker/containerlab available → versions captured."""

        def _fake_run(
            cmd: list[str], *args: object, **kwargs: object
        ) -> subprocess.CompletedProcess:
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout="Docker version 24.0.1, build abc"
                if cmd[0] == "docker"
                else "  containerlab version v0.59.0\n",
                stderr="",
            )

        with patch("fabricgym._infrastructure.environment.subprocess.run", side_effect=_fake_run):
            env = capture_environment()

        assert env.docker_version == "Docker version 24.0.1, build abc"
        assert env.containerlab_version == "containerlab version v0.59.0"
        assert env.kernel_version != ""
        assert env.platform != ""

    def test_tools_missing_is_not_fatal(self) -> None:
        """FileNotFoundError for docker/containerlab binaries → versions = None."""
        with patch(
            "fabricgym._infrastructure.environment.subprocess.run",
            side_effect=FileNotFoundError,
        ):
            env = capture_environment()

        assert env.docker_version is None
        assert env.containerlab_version is None
        # Static fields still populate — platform module doesn't shell out.
        assert env.platform != ""

    def test_timeout_is_not_fatal(self) -> None:
        """TimeoutExpired must be swallowed — env capture can't block a run."""
        with patch(
            "fabricgym._infrastructure.environment.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd="docker", timeout=2),
        ):
            env = capture_environment()

        assert env.docker_version is None
        assert env.containerlab_version is None


@pytest.mark.unit
class TestOrchestratorInjectsEnvironment:
    """A3 end-to-end: orchestrator.execute() must populate RunResults.environment."""

    def test_execute_result_has_environment(self, minimal_topology, traffic_workload) -> None:
        """Without A3's injection the validator used to shell out; now the
        orchestrator is responsible. Assert the injection wires through."""
        from unittest.mock import Mock

        from fabricgym._application.orchestrator import RunOrchestrator
        from fabricgym._domain.results import WorkloadMetrics
        from fabricgym._domain.run import Run

        exp = Run(
            name="test-env",
            topology=minimal_topology,
            workload=traffic_workload,
        )
        mock_runner = Mock()
        mock_runner.run.return_value = WorkloadMetrics(jct_seconds=1.0, throughput_gbps=10.0)

        orchestrator = RunOrchestrator(workload_runner=mock_runner)
        result = orchestrator.execute(exp)

        assert result.environment is not None
        # Static fields always populate, regardless of whether docker is installed.
        assert result.environment.platform != ""
        assert result.environment.kernel_version != ""
        assert result.environment.python_version != ""

    def test_execute_does_not_use_domain_capture_current(
        self, minimal_topology, traffic_workload
    ) -> None:
        """A3 regression: the domain's EnvironmentInfo must NOT have a
        capture_current classmethod anymore. Validators must stay pure."""
        from fabricgym._domain.schemas_v3 import EnvironmentInfo

        assert not hasattr(EnvironmentInfo, "capture_current"), (
            "EnvironmentInfo.capture_current leaked back into domain — "
            "move it to fabricgym/_infrastructure/environment.py"
        )

    def test_manifest_contains_environment_after_round_trip(
        self, minimal_topology, traffic_workload, tmp_path
    ) -> None:
        """End-to-end: orchestrator populates env → manifest reflects it."""
        import json
        from unittest.mock import Mock

        from fabricgym._application.orchestrator import RunOrchestrator
        from fabricgym._domain.results import WorkloadMetrics
        from fabricgym._domain.run import Run

        exp = Run(
            name="test-env-manifest",
            topology=minimal_topology,
            workload=traffic_workload,
        )
        mock_runner = Mock()
        mock_runner.run.return_value = WorkloadMetrics(jct_seconds=1.0, throughput_gbps=10.0)
        orchestrator = RunOrchestrator(workload_runner=mock_runner)
        result = orchestrator.execute(exp)
        result.save_to_directory(tmp_path)

        manifest = json.loads((tmp_path / "manifest.json").read_text())
        env = manifest.get("environment")
        assert env, "manifest has empty 'environment' — A3 injection broken"
        assert env.get("platform"), "environment.platform missing from manifest"


def test_environment_lists_plugin_packages(monkeypatch) -> None:
    monkeypatch.setattr(
        env_mod,
        "installed_plugin_packages",
        lambda: [PluginPackage(name="acme-a", version="1.2.0", editable=False)],
    )
    assert capture_environment().plugins[0].name == "acme-a"
