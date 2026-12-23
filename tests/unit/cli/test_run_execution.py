"""Tests for run_execution's auto-deploy plumbing."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import typer
from rich.console import Console


class TestLogInvocation:
    def test_logs_shell_quoted_argv(self, capsys, monkeypatch):
        """The exact CLI invocation must land in the run log so a finished
        log is self-describing (flags like --credentials leave no artifact)."""
        from fabricgym._cli.run_execution import _log_invocation
        from fabricgym._utils.logging import configure_logging

        monkeypatch.setattr(
            "sys.argv",
            ["fabricgym", "run", "trafficgen", "--tags", "collective=all to all"],
        )
        configure_logging(level="INFO", json_output=False)
        _log_invocation()

        out = capsys.readouterr().out
        assert "cli_invocation" in out
        assert "fabricgym run trafficgen --tags 'collective=all to all'" in out


@pytest.mark.usefixtures("workload_pushes_otlp")
class TestRunAutoDeploy:
    @pytest.fixture(autouse=True)
    def _platform_files(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        platforms = tmp_path / "fabric" / "platforms"
        platforms.mkdir(parents=True)
        (platforms / "nic-host.yaml").write_text(
            "file_kind: platform\nname: nic-host\ndeployer: nic-host\n"
            "addressing:\n  source: allocate\n  fabric_base: '10.0.0.0/24'\n"
            "  host_base: '10.0.0.0/24'\n"
            "  fabric_prefix: 24\n  host_prefix: 24\n"
            "role_defaults: {spine: {nos: linux}, leaf: {nos: linux}, host: {nos: linux}}\n"
            "kind_mappings:\n  linux:\n    config_method: ssh\n    telemetry: none\n"
        )
        (tmp_path / "fabric" / "bound").mkdir(parents=True)

    @pytest.mark.parametrize(
        ("flag", "bound_host", "expected"),
        [
            ("user@box", None, "user@box"),
            (None, "u@site", "u@site"),
            ("user@box", "u@site", "user@box"),
        ],
    )
    def test_run_threads_ssh_host_into_load_deployer(self, tmp_path, flag, bound_host, expected):
        """run --topology <nic-host bound> --ssh-host U@H must reach _load_deployer."""
        from fabricgym._domain.fabric.bound import BoundTopology

        bound = BoundTopology(
            name="test",
            platform="nic-host",
            template="clos",
            params={},
            nodes=[],
            links=[],
            ssh_host=bound_host,
        )
        bound_path = tmp_path / "fabric" / "bound" / "test.yaml"
        bound.save_yaml(bound_path)

        with (
            patch("fabricgym._cli.run_execution._load_deployer") as mock_load,
            patch("fabricgym._cli.run_execution.measure_bandwidth", return_value=None),
            patch("fabricgym._validation.topology_lint.TopologyLinter.fix_modeline"),
        ):
            mock_deployer = MagicMock()
            mock_deployed = MagicMock(
                platform="nic-host",
                hosts=lambda: [],
                nodes=[],
            )
            mock_deployed.model_copy.return_value = mock_deployed
            mock_deployed.save_yaml = MagicMock()
            mock_deployer.deploy.return_value = mock_deployed
            mock_load.return_value = mock_deployer

            from fabricgym._cli.run_execution import execute_workload

            try:
                # We expect a downstream typer.Exit / exception because we
                # haven't mocked the experiment runner. We only care that
                # _load_deployer was invoked with ssh_host before that point.
                execute_workload(
                    console=Console(),
                    topology=bound_path,
                    workload="traffic",
                    message_sizes="256",
                    repetitions=1,
                    tags="",
                    fresh_telemetry=False,
                    cicd=False,
                    generate_report=False,
                    adaptive_sampling=False,
                    cv_threshold=10.0,
                    max_repetitions=50,
                    output_dir=None,
                    save_process_logs=False,
                    quiet=True,
                    verbose=False,
                    credentials=None,
                    ssh_host=flag,
                )
            except Exception:
                pass  # downstream failure is expected; we only care about call_args

            assert mock_load.called
            kwargs = mock_load.call_args.kwargs
            assert kwargs.get("ssh_host") == expected

    def test_run_nic_host_bound_without_ssh_host_fails_clearly(self, tmp_path):
        from fabricgym._domain.fabric.bound import BoundTopology

        bound = BoundTopology(
            name="test",
            platform="nic-host",
            template="clos",
            params={},
            nodes=[],
            links=[],
        )
        bound_path = tmp_path / "fabric" / "bound" / "test.yaml"
        bound.save_yaml(bound_path)

        from fabricgym._cli.run_execution import execute_workload

        with pytest.raises(typer.BadParameter) as exc:
            execute_workload(
                console=Console(),
                topology=bound_path,
                workload="traffic",
                message_sizes="256",
                repetitions=1,
                tags="",
                fresh_telemetry=False,
                cicd=False,
                generate_report=False,
                adaptive_sampling=False,
                cv_threshold=10.0,
                max_repetitions=50,
                output_dir=None,
                save_process_logs=False,
                quiet=True,
                verbose=False,
                credentials=None,
                ssh_host=None,
            )
        assert "--ssh-host" in str(exc.value)
