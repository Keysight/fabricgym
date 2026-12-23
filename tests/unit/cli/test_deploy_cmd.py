"""Tests for deploy_cmd helpers and CLI plumbing."""

from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import typer
from typer.testing import CliRunner

from fabricgym._cli.fabric import _validate_deploy_inputs, fabric_app
from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._infrastructure.fabric.fabric_checks import BandwidthProbe
from tests.fabric_paths_helpers import library_only

_NOT_MEASURED = BandwidthProbe(None, "not measured")


@pytest.fixture(autouse=True)
def _hermetic_fabric_paths(monkeypatch):
    """Don't let a developer's real config/labs.yaml leak into these tests."""
    library_only(monkeypatch)


runner = CliRunner()


def _make_bound(platform: str, tmp_path: Path) -> BoundTopology:
    """Build a minimal BoundTopology for validation tests.

    The validator only inspects bound.platform; node/link content is
    irrelevant. We exercise BoundTopology.load_yaml indirectly elsewhere.
    """
    return BoundTopology(
        name="test",
        template="clos",
        params={},
        platform=platform,
        nodes=[],
        links=[],
    )


class TestValidateDeployInputs:
    def test_nic_host_without_ssh_host_raises(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "fabric" / "platforms").mkdir(parents=True)
        (tmp_path / "fabric" / "platforms" / "nic-host.yaml").write_text(
            "file_kind: platform\nname: nic-host\n"
            "addressing:\n  source: allocate\n  fabric_base: '10.0.0.0/24'\n"
            "  host_base: '10.0.0.0/24'\n"
            "  fabric_prefix: 24\n  host_prefix: 24\n"
            "role_defaults: {spine: {nos: linux}, leaf: {nos: linux}, host: {nos: linux}}\n"
            "kind_mappings:\n  linux:\n    config_method: ssh\n    telemetry: none\n"
        )
        bound = _make_bound("nic-host", tmp_path)
        with pytest.raises(typer.BadParameter) as exc:
            _validate_deploy_inputs(bound, ssh_host=None, read_dirs=[tmp_path / "fabric"])
        assert "--ssh-host" in str(exc.value)
        assert "nic-host" in str(exc.value)

    def test_nic_host_with_ssh_host_passes(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        bound = _make_bound("nic-host", tmp_path)
        _validate_deploy_inputs(
            bound, ssh_host="user@host", read_dirs=[tmp_path / "fabric"]
        )  # no raise

    def test_non_nic_host_with_ssh_host_warns(self, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "fabric" / "platforms").mkdir(parents=True)
        (tmp_path / "fabric" / "platforms" / "containerlab.yaml").write_text(
            "file_kind: platform\nname: containerlab\n"
            "addressing:\n  source: allocate\n  fabric_base: '10.0.0.0/24'\n"
            "  host_base: '10.0.0.0/24'\n"
            "  fabric_prefix: 24\n  host_prefix: 24\n"
            "role_defaults: {spine: {nos: linux}, leaf: {nos: linux}, host: {nos: linux}}\n"
            "kind_mappings:\n  linux:\n    config_method: exec\n    telemetry: none\n"
        )
        bound = _make_bound("containerlab", tmp_path)
        _validate_deploy_inputs(
            bound, ssh_host="user@host", read_dirs=[tmp_path / "fabric"]
        )  # no raise
        captured = capsys.readouterr()
        assert "SSH host ignored" in captured.out
        assert "containerlab" in captured.out

    def test_missing_platform_yaml_raises_for_clab(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        # No fabric/platforms/ directory.
        bound = _make_bound("containerlab", tmp_path)
        with pytest.raises(typer.BadParameter) as exc:
            _validate_deploy_inputs(bound, ssh_host=None, read_dirs=[tmp_path / "fabric"])
        assert "containerlab" in str(exc.value)
        assert "no definition" in str(exc.value)

    def test_missing_platform_yaml_not_required_for_nic_host(self, tmp_path, monkeypatch):
        """The nic-host deployer does not read its platform file at deploy."""
        monkeypatch.chdir(tmp_path)
        # No fabric/platforms/ directory.
        bound = _make_bound("nic-host", tmp_path)
        _validate_deploy_inputs(
            bound, ssh_host="user@host", read_dirs=[tmp_path / "fabric"]
        )  # no raise


class TestDeployCLI:
    @patch("fabricgym._cli.fabric._load_deployer")
    def test_deploy_with_bound_topology(self, mock_load, tmp_path):
        from fabricgym._domain.fabric.bound import BoundTopology
        from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

        bound = BoundTopology(
            name="test", template="clos", params={}, platform="containerlab", nodes=[], links=[]
        )
        bound_path = tmp_path / "bound.yaml"
        bound.save_yaml(bound_path)
        output_path = tmp_path / "deployed.yaml"
        mock_deployer = MagicMock()
        mock_deployer.deploy.return_value = DeployedTopology(
            name="test",
            state=DeploymentState.DEPLOYED,
            platform="containerlab",
            nodes=[],
            links=[],
            platform_stash={},
        )
        mock_load.return_value = mock_deployer
        result = runner.invoke(
            fabric_app, ["deploy", "--topology", str(bound_path), "--output", str(output_path)]
        )
        assert result.exit_code == 0, result.output
        assert output_path.exists()
        mock_deployer.deploy.assert_called_once()


class TestDeployPartialFailureCli:
    """I2: when deploy() raises DeployPartialFailure, the CLI must persist
    the carried partial (state=FAILED) topology to --output before exiting
    non-zero -- otherwise the applied_ops/config_baselines captured for
    whichever nodes already had a forced overwrite pushed would only ever
    have existed in memory."""

    @patch("fabricgym._cli.fabric._load_deployer")
    def test_partial_failure_saves_failed_topology_to_output(self, mock_load, tmp_path):
        from fabricgym._domain.fabric.bound import BoundTopology
        from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState
        from fabricgym._infrastructure.fabric.physical_deployer import DeployPartialFailure

        bound = BoundTopology(
            name="test", template="clos", params={}, platform="containerlab", nodes=[], links=[]
        )
        bound_path = tmp_path / "bound.yaml"
        bound.save_yaml(bound_path)
        output_path = tmp_path / "deployed.yaml"

        partial = DeployedTopology(
            name="test",
            state=DeploymentState.FAILED,
            platform="containerlab",
            nodes=[],
            links=[],
            platform_stash={
                "physical": {
                    "convergence_policies": {"leaf1": "permissive", "leaf2": "permissive"},
                    "config_baselines": {"leaf1": {"cfg": "pre-deploy-snapshot"}},
                    "applied_ops": {"leaf1": [{"kind": "modify", "table": "interface_mtu"}]},
                }
            },
        )
        mock_deployer = MagicMock()
        mock_deployer.deploy.side_effect = DeployPartialFailure(
            RuntimeError("post-apply verify failed on 'leaf2'"), partial_topology=partial
        )
        mock_load.return_value = mock_deployer

        result = runner.invoke(
            fabric_app, ["deploy", "--topology", str(bound_path), "--output", str(output_path)]
        )

        assert result.exit_code != 0
        assert "Deploy failed partway through" in result.output
        assert output_path.exists()
        saved = DeployedTopology.load_yaml(output_path)
        assert saved.state == DeploymentState.FAILED
        stash = saved.platform_stash["physical"]
        assert stash["config_baselines"] == {"leaf1": {"cfg": "pre-deploy-snapshot"}}
        assert "leaf2" not in stash["config_baselines"]


class TestLoadDeployer:
    def test_containerlab_loads_default_mapping(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "fabric" / "platforms").mkdir(parents=True)
        (tmp_path / "fabric" / "platforms" / "containerlab.yaml").write_text(
            "file_kind: platform\nname: containerlab\n"
            "addressing:\n  source: allocate\n  fabric_base: '10.0.0.0/24'\n"
            "  host_base: '10.0.0.0/24'\n"
            "  fabric_prefix: 24\n  host_prefix: 24\n"
            "role_defaults: {spine: {nos: linux}, leaf: {nos: linux}, host: {nos: linux}}\n"
            "kind_mappings:\n  linux:\n    config_method: exec\n    telemetry: none\n"
        )
        from fabricgym._cli.fabric import _load_deployer
        from fabricgym._infrastructure.fabric.containerlab_deployer import (
            NewContainerlabDeployer,
        )

        deployer = _load_deployer("containerlab")
        assert isinstance(deployer, NewContainerlabDeployer)

    def test_nic_host_takes_ssh_host_directly(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        # No fabric/platforms/ on disk; nic-host must not require it.
        from fabricgym._cli.fabric import _load_deployer
        from fabricgym._infrastructure.fabric.nic_host_deployer import (
            NicHostDeployer,
        )

        deployer = _load_deployer("nic-host", ssh_host="user@host")
        assert isinstance(deployer, NicHostDeployer)
        assert deployer._ssh_host == "user@host"

    def test_nic_host_without_ssh_host_raises(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        from fabricgym._cli.fabric import _load_deployer

        with pytest.raises(typer.BadParameter) as exc:
            _load_deployer("nic-host", ssh_host=None)
        assert "ssh_host" in str(exc.value)

    def test_physical_requires_credential_store(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "fabric" / "platforms").mkdir(parents=True)
        (tmp_path / "fabric" / "platforms" / "physical.yaml").write_text(
            "file_kind: platform\nname: physical\n"
            "addressing:\n  source: adopt\n"
            "role_defaults: {spine: {nos: linux}, leaf: {nos: linux}, host: {nos: linux}}\n"
            "kind_mappings:\n  sonic:\n    config_method: ssh\n    telemetry: none\n"
            "  linux:\n    config_method: ssh\n    telemetry: none\n"
        )
        from fabricgym._cli.fabric import _load_deployer

        with pytest.raises(typer.BadParameter) as exc:
            _load_deployer("physical")
        assert "credentials" in str(exc.value).lower()

    def test_unknown_platform_raises(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        from fabricgym._cli.fabric import _load_deployer

        with pytest.raises(typer.BadParameter) as exc:
            _load_deployer("nonsense")
        assert "Unknown platform" in str(exc.value)


PLATFORM_YAML = (
    "file_kind: platform\nname: containerlab\n"
    "addressing:\n  source: allocate\n  fabric_base: '10.0.0.0/24'\n"
    "  host_base: '10.0.0.0/24'\n"
    "  fabric_prefix: 24\n  host_prefix: 24\n"
    "role_defaults: {spine: {nos: linux}, leaf: {nos: linux}, host: {nos: linux}}\n"
    "kind_mappings:\n  linux:\n    config_method: exec\n    telemetry: none\n"
)


class TestFabricNameConflict:
    """FabricNameConflict must surface as a clean CLI error, not a raw traceback."""

    def _write_platform(self, root: Path, name: str = "containerlab") -> None:
        (root / "platforms").mkdir(parents=True, exist_ok=True)
        (root / "platforms" / f"{name}.yaml").write_text(PLATFORM_YAML)

    def test_validate_deploy_inputs_conflict_raises_bad_parameter(self, tmp_path, monkeypatch):
        """_validate_deploy_inputs raises typer.BadParameter (not RuntimeError) on conflict."""
        monkeypatch.chdir(tmp_path)
        # Two separate roots, each with a containerlab.yaml
        root_a = tmp_path / "root_a"
        root_b = tmp_path / "root_b"
        self._write_platform(root_a)
        self._write_platform(root_b)

        bound = _make_bound("containerlab", tmp_path)
        with pytest.raises(typer.BadParameter) as exc:
            _validate_deploy_inputs(bound, ssh_host=None, read_dirs=[root_a, root_b])
        msg = str(exc.value)
        assert "containerlab" in msg
        assert "multiple" in msg

    def test_validate_deploy_inputs_platform_in_other_lab_names_it(self, tmp_path):
        """A platform defined only in another lab dir is reported with that dir."""
        from fabricgym._config.fabric_paths import ScopedReadDirs

        root_a = tmp_path / "lab-a" / "fabric"
        root_b = tmp_path / "lab-b" / "fabric"
        root_a.mkdir(parents=True)
        self._write_platform(root_b)
        bound = _make_bound("containerlab", tmp_path)
        with pytest.raises(typer.BadParameter) as exc:
            _validate_deploy_inputs(
                bound, ssh_host=None, read_dirs=ScopedReadDirs([root_a], elsewhere=[root_b])
            )
        msg = str(exc.value)
        assert "another lab dir" in msg
        assert str(root_b) in msg

    def test_load_deployer_conflict_raises_bad_parameter(self, tmp_path, monkeypatch):
        """_load_deployer raises typer.BadParameter (not RuntimeError) on conflict."""
        monkeypatch.chdir(tmp_path)
        root_a = tmp_path / "root_a"
        root_b = tmp_path / "root_b"
        self._write_platform(root_a)
        self._write_platform(root_b)

        from fabricgym._cli.fabric import _load_deployer

        with pytest.raises(typer.BadParameter) as exc:
            _load_deployer("containerlab", read_dirs=[root_a, root_b])
        msg = str(exc.value)
        assert "containerlab" in msg
        assert "multiple" in msg

    def test_discover_profiles_conflict_exits_cleanly(self, tmp_path, monkeypatch):
        """_discover_profiles_from_binding exits with code 1 (not RuntimeError) on conflict."""
        monkeypatch.chdir(tmp_path)
        # Two roots each containing the same profile name
        root_a = tmp_path / "root_a"
        root_b = tmp_path / "root_b"
        profile_data = (
            "name: test-host\nkind: linux\nnos_version: latest\n"
            "nos_interface_naming: 'eth{n}'\n"
            "host_link_config:\n  - 'ip addr add {ip}/{prefix_len} dev {interface}'\n"
        )
        (root_a / "profiles").mkdir(parents=True)
        (root_b / "profiles").mkdir(parents=True)
        (root_a / "profiles" / "test-host.yaml").write_text(profile_data)
        (root_b / "profiles" / "test-host.yaml").write_text(profile_data)

        import typer as _typer
        from typer.testing import CliRunner as _Runner

        from fabricgym._cli.fabric import _discover_profiles_from_binding
        from fabricgym._domain.fabric.binding import RoleBinding

        binding = RoleBinding(defaults={"host": "test-host"})

        # Wrap the function in a minimal typer app to capture the typer.Exit cleanly
        _app = _typer.Typer()

        @_app.command()
        def _cmd():
            _discover_profiles_from_binding(binding, [root_a, root_b])

        r = _Runner().invoke(_app, [])
        assert r.exit_code == 1
        assert "multiple" in r.output or "multiple roots" in r.output


class TestDeployCli:
    @pytest.fixture(autouse=True)
    def _platform_files(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        platforms = tmp_path / "fabric" / "platforms"
        platforms.mkdir(parents=True)
        (platforms / "containerlab.yaml").write_text(
            "file_kind: platform\nname: containerlab\n"
            "addressing:\n  source: allocate\n  fabric_base: '10.0.0.0/24'\n"
            "  host_base: '10.0.0.0/24'\n"
            "  fabric_prefix: 24\n  host_prefix: 24\n"
            "role_defaults: {spine: {nos: linux}, leaf: {nos: linux}, host: {nos: linux}}\n"
            "kind_mappings:\n  linux:\n    config_method: exec\n    telemetry: none\n"
        )
        (platforms / "nic-host.yaml").write_text(
            "file_kind: platform\nname: nic-host\n"
            "addressing:\n  source: allocate\n  fabric_base: '10.0.0.0/24'\n"
            "  host_base: '10.0.0.0/24'\n"
            "  fabric_prefix: 24\n  host_prefix: 24\n"
            "role_defaults: {spine: {nos: linux}, leaf: {nos: linux}, host: {nos: linux}}\n"
            "kind_mappings:\n  linux:\n    config_method: ssh\n    telemetry: none\n"
        )
        (tmp_path / "fabric" / "bound").mkdir(parents=True)
        (tmp_path / "fabric" / "deployed").mkdir(parents=True)

    def _write_bound(self, tmp_path: Path, platform: str) -> Path:
        from fabricgym._domain.fabric.bound import BoundTopology

        bound = BoundTopology(
            name="test", template="clos", params={}, platform=platform, nodes=[], links=[]
        )
        path = tmp_path / "fabric" / "bound" / "test.yaml"
        bound.save_yaml(path)
        return path

    def test_deploy_nic_host_requires_ssh_host(self, tmp_path):
        from typer.testing import CliRunner

        from fabricgym._cli.fabric import fabric_app

        bound_path = self._write_bound(tmp_path, "nic-host")
        runner = CliRunner()
        result = runner.invoke(
            fabric_app,
            ["deploy", "--topology", str(bound_path), "--output", "test"],
        )
        assert result.exit_code != 0
        assert "--ssh-host" in result.output

    def test_deploy_nic_host_with_ssh_host_calls_load_deployer(self, tmp_path, monkeypatch):
        """End-to-end CLI invocation: --ssh-host reaches _load_deployer."""
        from unittest.mock import MagicMock, patch

        from typer.testing import CliRunner

        from fabricgym._cli.fabric import fabric_app

        bound_path = self._write_bound(tmp_path, "nic-host")
        with (
            patch("fabricgym._cli.fabric._load_deployer") as mock_load,
            patch("fabricgym._cli.fabric._check_connectivity", return_value=True),
            patch("fabricgym._cli.fabric._probe_bandwidth", return_value=_NOT_MEASURED),
        ):
            mock_deployer = MagicMock()
            mock_deployer.deploy.return_value = MagicMock(
                save_yaml=MagicMock(),
                model_copy=MagicMock(return_value=MagicMock()),
                platform="nic-host",
            )
            mock_load.return_value = mock_deployer
            runner = CliRunner()
            result = runner.invoke(
                fabric_app,
                [
                    "deploy",
                    "--topology",
                    str(bound_path),
                    "--output",
                    "test",
                    "--ssh-host",
                    "user@box",
                ],
            )
            # We only care that --ssh-host was threaded through.
            assert mock_load.called
            kwargs = mock_load.call_args.kwargs
            assert kwargs.get("ssh_host") == "user@box"

    def test_deploy_no_longer_accepts_platform_file(self, tmp_path):
        from typer.testing import CliRunner

        from fabricgym._cli.fabric import fabric_app

        bound_path = self._write_bound(tmp_path, "containerlab")
        runner = CliRunner()
        result = runner.invoke(
            fabric_app,
            [
                "deploy",
                "--topology",
                str(bound_path),
                "--output",
                "test",
                "--platform-file",
                "anything.yaml",
            ],
        )
        assert result.exit_code != 0
        # Click reports unknown options with "No such option".
        assert "No such option" in result.output or "Unknown" in result.output


class TestSiteSshHost:
    """The site's `ssh_host` reaches deploy through the bound; --ssh-host wins."""

    REPO_FABRIC: Path = Path(__file__).resolve().parents[3] / "fabric"

    def _bound(self, tmp_path: Path, monkeypatch, *, site_ssh_host: str | None) -> Path:
        from tests.fabric_paths_helpers import pin, pinned_paths

        monkeypatch.chdir(tmp_path)
        lab = tmp_path / "lab" / "fabric"
        (lab / "sites").mkdir(parents=True)
        site = "site: rig\nwhere: nic-host\n"
        if site_ssh_host is not None:
            site += f"ssh_host: {site_ssh_host}\n"
        (lab / "sites" / "rig.yaml").write_text(site)
        pin(monkeypatch, pinned_paths(self.REPO_FABRIC, lab))
        out = tmp_path / "b.yaml"
        spec = self.REPO_FABRIC / "examples" / "nic-host-linux.yaml"
        result = runner.invoke(
            fabric_app, ["build", str(spec), "--site", "rig", "--output", str(out)]
        )
        assert result.exit_code == 0, result.output
        return out

    def _deploy(self, bound_path: Path, tmp_path: Path, *extra: str):
        from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

        with patch("fabricgym._cli.fabric._load_deployer") as load:
            load.return_value.deploy.return_value = DeployedTopology(
                name="nic-host-linux",
                state=DeploymentState.DEPLOYED,
                platform="nic-host",
                nodes=[],
                links=[],
            )
            result = runner.invoke(
                fabric_app,
                ["deploy", "-t", str(bound_path), "-o", str(tmp_path / "d.yaml"), *extra],
                env={"COLUMNS": "300"},
            )
        return result, load

    def test_build_copies_the_site_ssh_host_into_the_bound(self, tmp_path, monkeypatch):
        bound = BoundTopology.load_yaml(self._bound(tmp_path, monkeypatch, site_ssh_host="u@rig"))
        assert bound.ssh_host == "u@rig"

    def test_a_site_without_ssh_host_leaves_the_hash_alone(self, tmp_path, monkeypatch):
        bound = BoundTopology.load_yaml(self._bound(tmp_path, monkeypatch, site_ssh_host=None))
        assert bound.ssh_host is None
        # The hash of a bound from before the field: its payload had no ssh_host key,
        # and its nodes, from before counter_poll too, had no counter_poll key.
        assert not bound.plugins and bound.site_dir is None and bound.addressing_source is None
        payload = bound.model_dump_json(
            by_alias=True,
            exclude_none=False,
            exclude={
                "ssh_host": True,
                "plugins": True,
                "site_dir": True,
                "addressing_source": True,
                "nodes": {
                    i: {"counter_poll"} for i, n in enumerate(bound.nodes) if n.counter_poll is None
                },
            },
        )
        assert '"counter_poll"' not in payload
        assert bound.content_hash() == hashlib.sha256(payload.encode("utf-8")).hexdigest()
        with_host = bound.model_copy(update={"ssh_host": "u@rig"})
        assert with_host.content_hash() != bound.content_hash()

    def test_deploy_uses_the_bound_ssh_host(self, tmp_path, monkeypatch):
        bound = self._bound(tmp_path, monkeypatch, site_ssh_host="u@rig")
        result, load = self._deploy(bound, tmp_path)
        assert result.exit_code == 0, result.output
        assert load.call_args.kwargs["ssh_host"] == "u@rig"

    def test_flag_overrides_the_bound_ssh_host(self, tmp_path, monkeypatch):
        bound = self._bound(tmp_path, monkeypatch, site_ssh_host="u@rig")
        result, load = self._deploy(bound, tmp_path, "--ssh-host", "v@other")
        assert result.exit_code == 0, result.output
        assert load.call_args.kwargs["ssh_host"] == "v@other"

    def test_neither_names_both_fixes(self, tmp_path, monkeypatch):
        bound = self._bound(tmp_path, monkeypatch, site_ssh_host=None)
        result, load = self._deploy(bound, tmp_path)
        assert result.exit_code == 2
        flat = " ".join(result.output.split())
        assert "nic-host deploy requires an SSH host" in flat
        assert "--ssh-host" in flat
        assert "set ssh_host: in the site file and rebuild" in flat
        load.assert_not_called()


class TestDeployBandwidthMessage:
    def _deploy(self, tmp_path, probe):
        from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

        bound = BoundTopology(
            name="test", template="clos", params={}, platform="containerlab", nodes=[], links=[]
        )
        bound_path = tmp_path / "bound.yaml"
        bound.save_yaml(bound_path)
        deployer = MagicMock()
        deployer.deploy.return_value = DeployedTopology(
            name="test",
            state=DeploymentState.DEPLOYED,
            platform="containerlab",
            nodes=[],
            links=[],
            platform_stash={},
        )
        with (
            patch("fabricgym._cli.fabric._load_deployer", return_value=deployer),
            patch("fabricgym._cli.fabric._check_connectivity", return_value=True),
            patch("fabricgym._cli.fabric._probe_bandwidth", return_value=probe),
        ):
            return runner.invoke(
                fabric_app,
                ["deploy", "--topology", str(bound_path), "--output", str(tmp_path / "d.yaml")],
            )

    def test_a_failed_probe_prints_one_line_with_its_reason(self, tmp_path):
        from fabricgym._infrastructure.fabric.fabric_checks import BandwidthProbe

        result = self._deploy(
            tmp_path, BandwidthProbe(None, "iperf3 from h2 to h1 failed: connection refused")
        )
        assert result.exit_code == 0, result.output
        assert (
            "Warning: bandwidth not measured: iperf3 from h2 to h1 failed: connection refused"
            in result.output
        )
        assert ">= 2 hosts" not in result.output and "Traceback" not in result.output

    def test_too_few_hosts_is_named_as_the_reason(self, tmp_path):
        from fabricgym._infrastructure.fabric.fabric_checks import BandwidthProbe

        result = self._deploy(
            tmp_path, BandwidthProbe(None, "fewer than 2 hosts that can run iperf3")
        )
        assert result.exit_code == 0, result.output
        assert (
            "Warning: bandwidth not measured: fewer than 2 hosts that can run iperf3"
            in result.output
        )
