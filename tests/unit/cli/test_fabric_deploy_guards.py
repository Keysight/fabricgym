"""Tests for the `fabric deploy` CLI guards: strict-convergence warning and
stale-deploy refusal (docs/site/contributing/design/desired-state-deploy.md#deploy-stash)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from fabricgym._cli.fabric import fabric_app
from fabricgym._domain.fabric.bound import BoundNode, BoundTopology
from fabricgym._domain.fabric.deployed import (
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.fabric.bound_validation import BoundL3Incomplete
from fabricgym._infrastructure.fabric.drift_checker import DriftError
from fabricgym._infrastructure.fabric.fabric_checks import BandwidthProbe
from fabricgym._infrastructure.fabric.managed_ssh import SSHConnectFailure
from fabricgym._infrastructure.fabric.physical_deployer import (
    DeployAttestationHalt,
    DeployValidationHalt,
    PhysicalPlatformDeployer,
)

_NOT_MEASURED = BandwidthProbe(None, "not measured")

pytestmark = pytest.mark.usefixtures("cwd_workspace")

runner = CliRunner()


def _deployed_node(*, name: str, hostname: str | None = None) -> DeployedNode:
    """Minimal DeployedNode for guard tests that don't care about interfaces/L3."""
    return DeployedNode(
        name=name,
        role=NodeRole.LEAF,
        tier=1,
        profile="sonic-leaf",
        kind="sonic",
        nos_version="1.0",
        fabric_ip=None,
        control_address="192.0.2.10",
        interfaces=[],
        executor=ExecutorConfig(type="ssh"),
        hostname=hostname,
    )


PLATFORM_YAML = (
    "file_kind: platform\nname: physical\n"
    "addressing:\n  source: adopt\n"
    "role_defaults: {spine: {nos: linux}, leaf: {nos: linux}, host: {nos: linux}}\n"
    "kind_mappings:\n  linux:\n    config_method: ssh\n    telemetry: none\n"
)


class TestFabricDeployGuards:
    @staticmethod
    def _platform_dir(tmp_path: Path) -> None:
        platforms = tmp_path / "fabric" / "platforms"
        platforms.mkdir(parents=True)
        (platforms / "physical.yaml").write_text(PLATFORM_YAML)
        (tmp_path / "fabric" / "bound").mkdir(parents=True)
        (tmp_path / "fabric" / "deployed").mkdir(parents=True)

    @staticmethod
    def _write_bound(
        tmp_path: Path,
        *,
        convergence: Literal["strict", "permissive"] = "permissive",
        credentials: str | None = None,
        initial_config: str | None = None,
        kind: str = "sonic",
    ) -> Path:
        bound = BoundTopology(
            name="test",
            template="clos",
            params={},
            platform="physical",
            credentials=credentials,
            nodes=[
                BoundNode(
                    name="leaf1",
                    role=NodeRole.LEAF,
                    tier=1,
                    profile="sonic-leaf",
                    kind=kind,
                    nos_version="1.0",
                    interfaces=[],
                    convergence=convergence,
                    initial_config=initial_config,
                )
            ],
            links=[],
        )
        path = tmp_path / "fabric" / "bound" / "test.yaml"
        bound.save_yaml(path)
        return path

    @staticmethod
    def _write_credentials(tmp_path: Path, label: str) -> None:
        creds = tmp_path / "fabric" / "credentials"
        creds.mkdir(parents=True, exist_ok=True)
        (creds / f"{label}.yaml").write_text(
            "file_kind: credentials\n"
            "credentials:\n"
            "  a-cred:\n"
            "    method: password\n"
            "    username: u\n"
            "    password: p\n"
        )

    @staticmethod
    def _write_deployed(
        output_path: Path,
        *,
        state: DeploymentState = DeploymentState.DEPLOYED,
        with_baselines: bool = True,
    ) -> None:
        stash = (
            {"physical": {"config_baselines": {"leaf1": {"foo": "bar"}}}} if with_baselines else {}
        )
        deployed = DeployedTopology(
            name="test",
            state=state,
            platform="physical",
            nodes=[],
            links=[],
            platform_stash=stash,
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        deployed.save_yaml(output_path)

    def test_stale_deploy_without_force_refuses(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(tmp_path)
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"
        self._write_deployed(output_path)

        with patch("fabricgym._cli.fabric._load_deployer") as mock_load:
            result = runner.invoke(
                fabric_app,
                ["deploy", "--topology", str(bound_path), "--output", str(output_path)],
            )
            assert result.exit_code != 0
            assert "not been destroyed" in result.output
            mock_load.assert_not_called()

    def test_stale_deploy_with_force_proceeds(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(tmp_path)
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"
        self._write_deployed(output_path)

        with (
            patch("fabricgym._cli.fabric._load_deployer") as mock_load,
            patch("fabricgym._cli.fabric._check_connectivity", return_value=True),
            patch("fabricgym._cli.fabric._probe_bandwidth", return_value=_NOT_MEASURED),
        ):
            mock_deployer = MagicMock()
            mock_deployer.deploy.return_value = DeployedTopology(
                name="test",
                state=DeploymentState.DEPLOYED,
                platform="physical",
                nodes=[],
                links=[],
                platform_stash={},
            )
            mock_load.return_value = mock_deployer
            result = runner.invoke(
                fabric_app,
                [
                    "deploy",
                    "--topology",
                    str(bound_path),
                    "--output",
                    str(output_path),
                    "--force",
                ],
            )
            assert result.exit_code == 0, result.output
            mock_deployer.deploy.assert_called_once()

    def test_drift_error_prints_clean_message_not_traceback(self, tmp_path, monkeypatch):
        """Pre-flight drift (hostname/LLDP/L3 mismatch) is an expected
        operational failure: deploy must print the checker's message and
        exit 1, not surface a traceback."""
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(tmp_path)
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"

        with patch("fabricgym._cli.fabric._load_deployer") as mock_load:
            mock_deployer = MagicMock()
            mock_deployer.deploy.side_effect = DriftError(
                "Hostname mismatch on 1 of 33 nodes:\n  switch1 ..."
            )
            mock_load.return_value = mock_deployer
            result = runner.invoke(
                fabric_app,
                ["deploy", "--topology", str(bound_path), "--output", str(output_path)],
            )
            assert result.exit_code == 1
            assert result.exception is None or isinstance(result.exception, SystemExit)
            assert "Hostname mismatch" in result.output

    def test_ssh_connect_failure_prints_clean_message_not_traceback(self, tmp_path, monkeypatch):
        """A node dropping SSH connections even after the executor's retries
        is an expected operational failure (loaded control plane, mgmt path
        flap): deploy must print the contextual message and exit 1, not
        surface a paramiko traceback."""
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(tmp_path)
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"

        with patch("fabricgym._cli.fabric._load_deployer") as mock_load:
            mock_deployer = MagicMock()
            mock_deployer.deploy.side_effect = SSHConnectFailure(
                host="192.0.2.10",
                attempts=3,
                reason="Error reading SSH protocol banner",
            )
            mock_load.return_value = mock_deployer
            result = runner.invoke(
                fabric_app,
                ["deploy", "--topology", str(bound_path), "--output", str(output_path)],
            )
            assert result.exit_code == 1
            assert result.exception is None or isinstance(result.exception, SystemExit)
            assert "192.0.2.10" in result.output
            assert "banner" in result.output

    def test_validation_halt_prints_clean_message_not_traceback(self, tmp_path, monkeypatch):
        """Bound/platform mismatches caught by deploy's pre-write validation
        (e.g. a routing profile on an L2-only platform) are operator errors:
        print the message and exit 1, no traceback."""
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(tmp_path)
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"

        with patch("fabricgym._cli.fabric._load_deployer") as mock_load:
            mock_deployer = MagicMock()
            mock_deployer.deploy.side_effect = DeployValidationHalt(
                "node 'leaf1' declares routing 'frr-bgp' but platform is source: none"
            )
            mock_load.return_value = mock_deployer
            result = runner.invoke(
                fabric_app,
                ["deploy", "--topology", str(bound_path), "--output", str(output_path)],
            )
            assert result.exit_code == 1
            assert result.exception is None or isinstance(result.exception, SystemExit)
            assert "frr-bgp" in result.output

    @pytest.mark.parametrize(
        "exc",
        [
            BoundL3Incomplete("Bound topology has null L3 fields:\n  - leaf1 missing BGP identity"),
        ],
        ids=["bound-l3-incomplete"],
    )
    def test_pre_write_check_failure_is_clean_and_claims_no_partial_writes(
        self, tmp_path, monkeypatch, exc
    ):
        """Deploy's pre-write checks (e.g. null L3 in the bound) fail before
        any device is touched: one clean
        message, exit 1, no traceback, and no "devices configured before the
        failure keep their new configuration" recovery hint."""
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(tmp_path)
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"

        with patch("fabricgym._cli.fabric._load_deployer") as mock_load:
            mock_deployer = MagicMock()
            mock_deployer.deploy.side_effect = exc
            mock_load.return_value = mock_deployer
            result = runner.invoke(
                fabric_app,
                ["deploy", "--topology", str(bound_path), "--output", str(output_path)],
            )
        assert result.exit_code == 1
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert str(exc).splitlines()[0] in result.output
        assert "keep their new configuration" not in result.output

    def test_attestation_halt_prints_clean_message_not_traceback(self, tmp_path, monkeypatch):
        """A post-apply attestation failure is a spec-designed loud halt
        (e.g. permissive owned config not matching the intended target):
        print the deployer's message and exit 1, no traceback."""
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(tmp_path)
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"

        with patch("fabricgym._cli.fabric._load_deployer") as mock_load:
            mock_deployer = MagicMock()
            mock_deployer.deploy.side_effect = DeployAttestationHalt(
                "permissive attestation failed on 'leaf1': owned config does "
                "not match the intended target"
            )
            mock_load.return_value = mock_deployer
            result = runner.invoke(
                fabric_app,
                ["deploy", "--topology", str(bound_path), "--output", str(output_path)],
            )
            assert result.exit_code == 1
            assert result.exception is None or isinstance(result.exception, SystemExit)
            assert "permissive attestation failed on 'leaf1'" in result.output
            assert "Traceback" not in result.output

    def test_credentials_flag_conflicts_with_bound_label(self, tmp_path, monkeypatch):
        """A bound that already embeds a credentials label (stamped from the
        site file) has one source of truth — an explicit --credentials on
        deploy is a conflict, not an override: fail before deploying."""
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(tmp_path, credentials="site-creds")
        self._write_credentials(tmp_path, "site-creds")
        self._write_credentials(tmp_path, "flag-creds")
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"

        with patch("fabricgym._cli.fabric._load_deployer") as mock_load:
            result = runner.invoke(
                fabric_app,
                [
                    "deploy",
                    "--topology",
                    str(bound_path),
                    "--output",
                    str(output_path),
                    "--credentials",
                    "flag-creds",
                ],
            )
            assert result.exit_code == 1
            assert result.exception is None or isinstance(result.exception, SystemExit)
            assert "site-creds" in result.output
            assert "flag-creds" in result.output
            mock_load.assert_not_called()

    def test_credentials_flag_stamped_into_deployed_when_bound_has_none(
        self, tmp_path, monkeypatch
    ):
        """When the bound carries no label, an explicit --credentials is the
        operator's choice of store — persist it into the deployed artifact
        so `run` finds it without the flag."""
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(tmp_path)
        self._write_credentials(tmp_path, "flag-creds")
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"

        with (
            patch("fabricgym._cli.fabric._load_deployer") as mock_load,
            patch("fabricgym._cli.fabric._check_connectivity", return_value=True),
            patch("fabricgym._cli.fabric._probe_bandwidth", return_value=_NOT_MEASURED),
        ):
            mock_deployer = MagicMock()
            mock_deployer.deploy.return_value = DeployedTopology(
                name="test",
                state=DeploymentState.DEPLOYED,
                platform="physical",
                nodes=[],
                links=[],
                platform_stash={},
            )
            mock_load.return_value = mock_deployer
            result = runner.invoke(
                fabric_app,
                [
                    "deploy",
                    "--topology",
                    str(bound_path),
                    "--output",
                    str(output_path),
                    "--credentials",
                    "flag-creds",
                ],
            )
            assert result.exit_code == 0, result.output
            saved = DeployedTopology.load_yaml(output_path)
            assert saved.credentials == "flag-creds"

    def test_strict_convergence_node_warns(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(tmp_path, convergence="strict")
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"

        with (
            patch("fabricgym._cli.fabric._load_deployer") as mock_load,
            patch("fabricgym._cli.fabric._check_connectivity", return_value=True),
            patch("fabricgym._cli.fabric._probe_bandwidth", return_value=_NOT_MEASURED),
        ):
            mock_deployer = MagicMock()
            mock_deployer.deploy.return_value = DeployedTopology(
                name="test",
                state=DeploymentState.DEPLOYED,
                platform="physical",
                nodes=[],
                links=[],
                platform_stash={},
            )
            mock_load.return_value = mock_deployer
            result = runner.invoke(
                fabric_app,
                ["deploy", "--topology", str(bound_path), "--output", str(output_path)],
            )
            assert result.exit_code == 0, result.output
            assert "NOTE: strict convergence on 1 node(s) (leaf1)" in result.output
            assert "falls back to a config reload" in result.output

    def test_rebless_baseline_without_strict_nodes_refuses(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(tmp_path)  # permissive only
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"

        with patch("fabricgym._cli.fabric._load_deployer") as mock_load:
            result = runner.invoke(
                fabric_app,
                [
                    "deploy",
                    "--topology",
                    str(bound_path),
                    "--output",
                    str(output_path),
                    "--rebless-baseline",
                ],
            )
            assert result.exit_code == 1
            assert "no strict-convergence nodes" in result.output
            mock_load.assert_not_called()

    def test_deploy_passes_prior_baselines_and_rebless_to_physical_deployer(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(tmp_path, convergence="strict")
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"
        prior = DeployedTopology(
            name="test",
            state=DeploymentState.DESTROYED,
            platform="physical",
            nodes=[],
            links=[],
            platform_stash={"physical": {"deploy_baselines": {"leaf1": {"AAA": {"a": "1"}}}}},
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        prior.save_yaml(output_path)

        with (
            patch("fabricgym._cli.fabric._load_deployer") as mock_load,
            patch("fabricgym._cli.fabric._check_connectivity", return_value=True),
            patch("fabricgym._cli.fabric._probe_bandwidth", return_value=_NOT_MEASURED),
        ):
            mock_deployer = MagicMock(spec=PhysicalPlatformDeployer)
            mock_deployer.deploy.return_value = prior.model_copy(
                update={"state": DeploymentState.DEPLOYED}
            )
            mock_load.return_value = mock_deployer
            result = runner.invoke(
                fabric_app,
                [
                    "deploy",
                    "--topology",
                    str(bound_path),
                    "--output",
                    str(output_path),
                    "--rebless-baseline",
                ],
            )
            assert result.exit_code == 0, result.output
            _, kwargs = mock_deployer.deploy.call_args
            assert kwargs["prior_baselines"] == {"leaf1": {"AAA": {"a": "1"}}}
            assert kwargs["rebless_baseline"] is True

    @staticmethod
    def _deployed_ok() -> DeployedTopology:
        return DeployedTopology(
            name="test",
            state=DeploymentState.DEPLOYED,
            platform="physical",
            nodes=[],
            links=[],
            platform_stash={},
        )

    def test_permissive_initial_config_prompts_for_confirmation(self, tmp_path, monkeypatch):
        """initial_config under permissive is almost always a mis-authoring
        (the user meant strict): warn loudly and require confirmation."""
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(tmp_path, initial_config=str(tmp_path / "golden.json"))
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"

        with patch("fabricgym._cli.fabric._load_deployer") as mock_load:
            result = runner.invoke(
                fabric_app,
                ["deploy", "--topology", str(bound_path), "--output", str(output_path)],
                input="n\n",
            )
            assert result.exit_code != 0
            assert "unnecessary" in result.output
            assert "convergence: strict" in result.output
            mock_load.assert_not_called()

    def test_permissive_initial_config_proceeds_on_confirmation(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(tmp_path, initial_config=str(tmp_path / "golden.json"))
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"

        with (
            patch("fabricgym._cli.fabric._load_deployer") as mock_load,
            patch("fabricgym._cli.fabric._check_connectivity", return_value=True),
            patch("fabricgym._cli.fabric._probe_bandwidth", return_value=_NOT_MEASURED),
        ):
            mock_deployer = MagicMock()
            mock_deployer.deploy.return_value = self._deployed_ok()
            mock_load.return_value = mock_deployer
            result = runner.invoke(
                fabric_app,
                ["deploy", "--topology", str(bound_path), "--output", str(output_path)],
                input="y\n",
            )
            assert result.exit_code == 0, result.output
            mock_deployer.deploy.assert_called_once()

    def _permissive_setup(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(tmp_path, initial_config=str(tmp_path / "golden.json"))
        return bound_path, tmp_path / "fabric" / "deployed" / "test.yaml"

    def test_permissive_warning_without_terminal_exits_3(self, tmp_path, monkeypatch):
        monkeypatch.setattr("fabricgym._cli.fabric._stdin_is_terminal", lambda: False)
        bound_path, output_path = self._permissive_setup(tmp_path, monkeypatch)
        with patch("fabricgym._cli.fabric._load_deployer") as mock_load:
            result = runner.invoke(
                fabric_app, ["deploy", "--topology", str(bound_path), "--output", str(output_path)]
            )
        assert result.exit_code == 3, result.output
        assert "unnecessary" in result.stdout
        assert "unnecessary" not in result.stderr
        mock_load.assert_not_called()

    def test_permissive_warning_with_yes_proceeds(self, tmp_path, monkeypatch):
        monkeypatch.setattr("fabricgym._cli.fabric._stdin_is_terminal", lambda: False)
        bound_path, output_path = self._permissive_setup(tmp_path, monkeypatch)
        with (
            patch("fabricgym._cli.fabric._load_deployer") as mock_load,
            patch("fabricgym._cli.fabric._check_connectivity", return_value=True),
            patch("fabricgym._cli.fabric._probe_bandwidth", return_value=_NOT_MEASURED),
        ):
            mock_deployer = MagicMock()
            mock_deployer.deploy.return_value = self._deployed_ok()
            mock_load.return_value = mock_deployer
            result = runner.invoke(
                fabric_app,
                ["deploy", "--topology", str(bound_path), "--output", str(output_path), "--yes"],
            )
        assert result.exit_code == 0, result.output
        mock_deployer.deploy.assert_called_once()

    @staticmethod
    def _forbid_every_read(monkeypatch):
        """Make any attempt to wait on a person raise, inside CliRunner too.

        CliRunner.invoke swaps sys.stdin and the prompt functions, so traps
        installed on sys.stdin alone never fire; patch the click/typer layer."""

        def _boom(*_a, **_k):
            raise AssertionError("tried to wait for an answer without a terminal")

        monkeypatch.setattr("typer.confirm", _boom)
        monkeypatch.setattr("typer._click.termui.visible_prompt_func", _boom)
        monkeypatch.setattr("typer._click.termui.hidden_prompt_func", _boom)
        monkeypatch.setattr("builtins.input", _boom)

    def test_permissive_confirmation_never_prompts_without_terminal(self, tmp_path, monkeypatch):
        """With no terminal the permissive warning exits 3 without calling any
        prompt function (typer/click/input all raise). The other two waits are
        covered by test_nic_host_deploy_without_terminal_never_prompts and
        TestContainerlabSudo."""
        monkeypatch.setattr("fabricgym._cli.fabric._stdin_is_terminal", lambda: False)
        self._forbid_every_read(monkeypatch)
        bound_path, output_path = self._permissive_setup(tmp_path, monkeypatch)
        with patch("fabricgym._cli.fabric._load_deployer"):
            result = runner.invoke(
                fabric_app, ["deploy", "--topology", str(bound_path), "--output", str(output_path)]
            )
        assert result.exit_code == 3, result.output
        assert not isinstance(result.exception, AssertionError)

    def test_nic_host_deploy_without_terminal_never_prompts(self, tmp_path, monkeypatch):
        """A real nic-host deployer with no configured SSH user fails with the
        error and never asks for one."""
        from fabricgym._config.settings import ConfigValidator, FabricGymSettings

        monkeypatch.chdir(tmp_path)
        (tmp_path / "fabric" / "bound").mkdir(parents=True)
        (tmp_path / "fabric" / "deployed").mkdir(parents=True)
        bound = BoundTopology(
            name="test",
            template="clos",
            params={},
            platform="nic-host",
            nodes=[
                BoundNode(
                    name="host0",
                    role=NodeRole.HOST,
                    tier=0,
                    profile="p",
                    kind="linux",
                    nos_version="1.0",
                    interfaces=[],
                )
            ],
            links=[],
        )
        bound_path = tmp_path / "fabric" / "bound" / "test.yaml"
        bound.save_yaml(bound_path)
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"
        validator = ConfigValidator(FabricGymSettings(), tmp_path)
        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.nic_host_deployer.get_validator", lambda: validator
        )
        monkeypatch.setattr("fabricgym._cli.fabric._stdin_is_terminal", lambda: False)
        monkeypatch.delenv("FABRICGYM_INTERACTIVE", raising=False)
        monkeypatch.setattr(ConfigValidator, "_is_interactive", lambda self: False)
        self._forbid_every_read(monkeypatch)
        result = runner.invoke(
            fabric_app,
            [
                "deploy",
                "--topology",
                str(bound_path),
                "--output",
                str(output_path),
                "--ssh-host",
                "lab1",
            ],
        )
        assert result.exit_code == 1, result.output
        assert isinstance(result.exception, SystemExit), result.exception
        assert "no SSH user for lab1" in result.output

    def test_yes_does_not_bypass_the_undestroyed_deploy_refusal(self, tmp_path, monkeypatch):
        """The stale-deploy refusal runs before the permissive confirmation, so
        this path never reaches that warning; the test only guards against
        --yes being wired into --force."""
        bound_path, output_path = self._permissive_setup(tmp_path, monkeypatch)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        stale = self._deployed_ok()
        stale.platform_stash = {"physical": {"config_baselines": {"leaf1": {"a": "1"}}}}
        stale.save_yaml(output_path)
        with patch("fabricgym._cli.fabric._load_deployer") as mock_load:
            result = runner.invoke(
                fabric_app,
                ["deploy", "--topology", str(bound_path), "--output", str(output_path), "--yes"],
            )
        assert result.exit_code != 0
        assert "has not been destroyed" in result.output
        mock_load.assert_not_called()

    def test_strict_initial_config_does_not_prompt(self, tmp_path, monkeypatch):
        """Strict is the intended pairing — no warning, no prompt (an unanswered
        confirm on empty stdin would abort, so exit 0 proves none was asked)."""
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(
            tmp_path, convergence="strict", initial_config=str(tmp_path / "golden.json")
        )
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"

        with (
            patch("fabricgym._cli.fabric._load_deployer") as mock_load,
            patch("fabricgym._cli.fabric._check_connectivity", return_value=True),
            patch("fabricgym._cli.fabric._probe_bandwidth", return_value=_NOT_MEASURED),
        ):
            mock_deployer = MagicMock()
            mock_deployer.deploy.return_value = self._deployed_ok()
            mock_load.return_value = mock_deployer
            result = runner.invoke(
                fabric_app,
                ["deploy", "--topology", str(bound_path), "--output", str(output_path)],
            )
            assert result.exit_code == 0, result.output
            assert "unnecessary" not in result.output

    def test_permissive_initial_config_does_not_prompt_after_first_deploy(
        self, tmp_path, monkeypatch
    ):
        """initial_config is inert once a deploy stash exists, so re-deploys
        must not re-ask (they'd block every unattended re-run)."""
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(tmp_path, initial_config=str(tmp_path / "golden.json"))
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"
        prior = DeployedTopology(
            name="test",
            state=DeploymentState.DESTROYED,
            platform="physical",
            nodes=[],
            links=[],
            platform_stash={"physical": {"deploy_baselines": {"leaf1": {"AAA": {"a": "1"}}}}},
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        prior.save_yaml(output_path)

        with (
            patch("fabricgym._cli.fabric._load_deployer") as mock_load,
            patch("fabricgym._cli.fabric._check_connectivity", return_value=True),
            patch("fabricgym._cli.fabric._probe_bandwidth", return_value=_NOT_MEASURED),
        ):
            mock_deployer = MagicMock()
            mock_deployer.deploy.return_value = self._deployed_ok()
            mock_load.return_value = mock_deployer
            result = runner.invoke(
                fabric_app,
                ["deploy", "--topology", str(bound_path), "--output", str(output_path)],
            )
            assert result.exit_code == 0, result.output
            assert "unnecessary" not in result.output

    def test_deploy_passes_prior_hostnames_to_physical_deployer(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        self._platform_dir(tmp_path)
        bound_path = self._write_bound(tmp_path)
        output_path = tmp_path / "fabric" / "deployed" / "test.yaml"
        deployed = DeployedTopology(
            name="test",
            state=DeploymentState.DESTROYED,
            platform="physical",
            nodes=[_deployed_node(name="leaf1", hostname="recorded-name")],
            links=[],
            platform_stash={},
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        deployed.save_yaml(output_path)

        with (
            patch("fabricgym._cli.fabric._load_deployer") as mock_load,
            patch("fabricgym._cli.fabric._check_connectivity", return_value=True),
            patch("fabricgym._cli.fabric._probe_bandwidth", return_value=_NOT_MEASURED),
        ):
            mock_deployer = MagicMock(spec=PhysicalPlatformDeployer)
            mock_deployer.deploy.return_value = deployed
            mock_load.return_value = mock_deployer
            result = runner.invoke(
                fabric_app, ["deploy", "--topology", str(bound_path), "--output", str(output_path)]
            )
            assert result.exit_code == 0, result.output
            _, kwargs = mock_deployer.deploy.call_args
            assert kwargs["prior_hostnames"] == {"leaf1": "recorded-name"}
