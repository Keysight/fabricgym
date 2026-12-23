"""Tests for `fabricgym fabric cleanup` (formerly `cleanup topology`)."""

from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from tests.fabric_paths_helpers import library_only

runner = CliRunner()


@pytest.fixture(autouse=True)
def _library_only(monkeypatch):
    """Path inputs outside every hierarchy fall to the write target; ignore the real config."""
    library_only(monkeypatch)


class TestCleanupTopology:
    @patch("fabricgym._cli.fabric._load_deployer")
    def test_cleanup_topology_calls_deployer_destroy(self, mock_load, tmp_path):
        from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

        deployed = DeployedTopology(
            name="test-topo",
            state=DeploymentState.DEPLOYED,
            platform="containerlab",
            nodes=[],
            links=[],
            platform_stash={},
        )
        deployed_path = tmp_path / "deployed.yaml"
        deployed.save_yaml(deployed_path)

        mock_deployer = MagicMock()
        mock_load.return_value = mock_deployer

        from fabricgym._cli.fabric import fabric_app

        result = runner.invoke(fabric_app, ["cleanup", "--topology", str(deployed_path)])
        assert result.exit_code == 0, result.output
        mock_load.assert_called_once()
        assert mock_load.call_args.args == ("containerlab",)
        assert mock_load.call_args.kwargs["credential_store"] is None
        assert mock_load.call_args.kwargs["ssh_host"] is None
        assert list(mock_load.call_args.kwargs["read_dirs"])
        mock_deployer.destroy.assert_called_once()
        call_arg = mock_deployer.destroy.call_args[0][0]
        assert call_arg.name == "test-topo"
        assert call_arg.platform == "containerlab"
        assert "Destroying" in result.output
        assert "destroyed" in result.output

    @patch("fabricgym._cli.fabric._load_deployer")
    def test_cleanup_topology_force_passes_force_to_destroy(self, mock_load, tmp_path):
        from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

        deployed = DeployedTopology(
            name="test-topo",
            state=DeploymentState.DEPLOYED,
            platform="containerlab",
            nodes=[],
            links=[],
            platform_stash={},
        )
        deployed_path = tmp_path / "deployed.yaml"
        deployed.save_yaml(deployed_path)

        mock_deployer = MagicMock()
        mock_load.return_value = mock_deployer

        from fabricgym._cli.fabric import fabric_app

        result = runner.invoke(
            fabric_app,
            ["cleanup", "--topology", str(deployed_path), "--force", "--yes"],
        )
        assert result.exit_code == 0, result.output
        mock_deployer.destroy.assert_called_once()
        assert mock_deployer.destroy.call_args.kwargs.get("force") is True

    @patch("fabricgym._cli.fabric._load_deployer")
    def test_cleanup_topology_reads_ssh_host_from_stash(self, mock_load, tmp_path):
        from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

        deployed = DeployedTopology(
            name="nh-topo",
            state=DeploymentState.DEPLOYED,
            platform="nic-host",
            nodes=[],
            links=[],
            platform_stash={"nic-host": {"ssh_host": "user@host"}},
        )
        deployed_path = tmp_path / "deployed.yaml"
        deployed.save_yaml(deployed_path)

        mock_deployer = MagicMock()
        mock_load.return_value = mock_deployer

        from fabricgym._cli.fabric import fabric_app

        result = runner.invoke(
            fabric_app,
            ["cleanup", "--topology", str(deployed_path)],
        )
        assert result.exit_code == 0, result.output
        kwargs = mock_load.call_args.kwargs
        assert kwargs.get("ssh_host") == "user@host"
        assert kwargs.get("credential_store") is None
        positional = mock_load.call_args.args
        assert positional[0] == "nic-host"

    @patch("fabricgym._cli.fabric._load_deployer")
    def test_failed_teardown_exits_nonzero_and_keeps_the_record(self, mock_load, tmp_path):
        """A node whose teardown failed fails the command, names the node,
        and leaves the record deployed so cleanup can be rerun."""
        from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState
        from fabricgym._infrastructure.fabric.protocols import PlatformDeployer, TeardownFailed

        class _OneNodeFails(PlatformDeployer):
            def deploy(self, bound):  # pragma: no cover - not exercised
                raise NotImplementedError

            def plan_destroy(self, deployed, credentials, *, force=False):  # pragma: no cover
                return []

            def _platform_destroy(self, deployed, *, force=False):
                raise TeardownFailed(
                    "teardown failed on 1 node(s); the rest of each failed node's "
                    "teardown (including its config save) did not run:\n"
                    "  leaf1: SSH batch execution failed on 10.0.0.1"
                )

        deployed = DeployedTopology(
            name="test-topo",
            state=DeploymentState.DEPLOYED,
            platform="containerlab",
            nodes=[],
            links=[],
            platform_stash={},
        )
        deployed_path = tmp_path / "deployed.yaml"
        deployed.save_yaml(deployed_path)
        mock_load.return_value = _OneNodeFails()

        from fabricgym._cli.fabric import fabric_app

        result = runner.invoke(fabric_app, ["cleanup", "--topology", str(deployed_path)])
        assert result.exit_code == 1, result.output
        assert "leaf1: SSH batch execution failed" in result.output
        assert "NOT destroyed" in result.output
        assert f"fabricgym cleanup fabric -t {deployed_path}" in result.output
        assert "✓" not in result.output
        reloaded = DeployedTopology.load_yaml(deployed_path)
        assert reloaded.state == DeploymentState.DEPLOYED
        assert reloaded.destroyed_at is None


def _save(tmp_path, **kw):
    from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

    fields = {
        "name": "lab1",
        "state": DeploymentState.DEPLOYED,
        "platform": "containerlab",
        "nodes": [],
        "links": [],
        "platform_stash": {
            "containerlab": {
                "lab_name": "lab1",
                "topo_file": "/tmp/lab1.clab.yaml",
                "containers": [{"name": "clab-lab1-s1"}],
            }
        },
    }
    fields.update(kw)
    path = tmp_path / "lab1.yaml"
    DeployedTopology(**fields).save_yaml(path)
    return path


def _plan(args):
    import json

    from fabricgym._cli.fabric import fabric_app

    result = runner.invoke(fabric_app, ["cleanup", *args, "--plan"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout), result


class TestCleanupPlan:
    """`cleanup fabric -t X --plan`: JSON on stdout, nothing touched."""

    @patch("fabricgym._infrastructure.fabric.containerlab_deployer.subprocess")
    def test_plan_cli_json_shape(self, mock_subprocess, tmp_path):
        path = _save(tmp_path)
        before = path.read_text()
        plan, _ = _plan(["-t", str(path)])
        assert set(plan) == {"deployed", "platform", "steps"}
        assert plan["deployed"] == str(path)
        assert plan["platform"] == "containerlab"
        assert [s["action"] for s in plan["steps"]] == ["verify-owner", "remove-lab"]
        for step in plan["steps"]:
            assert set(step) == {"node", "action", "summary", "commands"}
            assert isinstance(step["commands"], list)
        # Touching nothing: no containerlab call, the file is not marked destroyed.
        mock_subprocess.run.assert_not_called()
        assert path.read_text() == before

    def test_plan_for_destroyed_refuses(self, tmp_path):
        from fabricgym._domain.fabric.deployed import DeploymentState

        path = _save(tmp_path, state=DeploymentState.DESTROYED, destroyed_at="2026-11-01T00:00:00Z")
        plan, _ = _plan(["-t", str(path)])
        [step] = plan["steps"]
        assert step["action"] == "refuse"
        assert step["node"] is None
        assert "already destroyed" in step["summary"]

    def test_plan_for_empty_clab_stash_skips_and_says_so(self, tmp_path):
        """Destroy proceeds here (removes nothing, marks the file destroyed),
        so the plan is a skip, not a refusal: `refuse` only where destroy stops."""
        plan, _ = _plan(["-t", str(_save(tmp_path, platform_stash={}))])
        [step] = plan["steps"]
        assert step["action"] == "skip"
        assert step["node"] is None
        assert "nothing will be removed" in step["summary"]

    def test_plan_for_nic_host_without_ssh_host_refuses(self, tmp_path):
        path = _save(tmp_path, platform="nic-host", platform_stash={})
        plan, _ = _plan(["-t", str(path)])
        [step] = plan["steps"]
        assert step["action"] == "refuse"
        assert "ssh_host" in step["summary"]

    def test_plan_for_physical_without_credentials_refuses(self, tmp_path, monkeypatch):
        from fabricgym._config.settings import get_settings

        monkeypatch.setattr(get_settings(), "credentials_file", None, raising=False)
        path = _save(tmp_path, platform="physical", platform_stash={"physical": {}})
        plan, _ = _plan(["-t", str(path)])
        [step] = plan["steps"]
        assert step["action"] == "refuse"
        assert "credentials" in step["summary"]

    @patch("fabricgym._cli.fabric._load_deployer")
    def test_plan_passes_force_and_never_destroys(self, mock_load, tmp_path):
        from fabricgym._infrastructure.fabric.destroy_plan import DestroyStep

        mock_deployer = MagicMock()
        mock_deployer.plan_destroy.return_value = [
            DestroyStep(node="s1", action="verify-hostname", summary="x")
        ]
        mock_load.return_value = mock_deployer
        plan, _ = _plan(["-t", str(_save(tmp_path)), "--force"])
        assert plan["steps"][0]["node"] == "s1"
        assert mock_deployer.plan_destroy.call_args.kwargs.get("force") is True
        mock_deployer.destroy.assert_not_called()


def _deployed_file(tmp_path, state="deployed"):
    from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

    deployed = DeployedTopology(
        name="test-topo",
        state=DeploymentState(state),
        platform="containerlab",
        nodes=[],
        links=[],
        platform_stash={},
    )
    path = tmp_path / "deployed.yaml"
    deployed.save_yaml(path)
    return path


_PLAN = {
    "deployed": "x",
    "platform": "containerlab",
    "steps": [
        {
            "node": None,
            "action": "verify-owner",
            "summary": "Checks the lab is ours.",
            "commands": [],
        },
        {
            "node": None,
            "action": "remove-lab",
            "summary": "Removes lab clab-test-topo.",
            "commands": [],
        },
        {
            "node": None,
            "action": "mark-destroyed",
            "summary": "Marks it destroyed.",
            "commands": [],
        },
    ],
}


class TestCleanupForget:
    """`cleanup fabric -t X --forget`: the record says destroyed, nothing is torn down, and
    what the teardown would have done is listed as left as it is."""

    @patch("fabricgym._cli.fabric._destroy_plan_payload", return_value=_PLAN)
    @patch("fabricgym._cli.fabric._load_deployer")
    def test_forget_marks_the_record_and_tears_nothing_down(self, mock_load, _plan, tmp_path):
        from fabricgym._cli.fabric import fabric_app
        from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

        path = _deployed_file(tmp_path)
        result = runner.invoke(fabric_app, ["cleanup", "-t", str(path), "--forget", "--yes"])
        assert result.exit_code == 0, result.output
        mock_load.assert_not_called()
        after = DeployedTopology.load_yaml(path)
        assert after.state == DeploymentState.DESTROYED
        assert after.destroyed_by == "forgotten"
        # What cleanup would have changed is named as left; its checks and its own
        # mark-destroyed step are not.
        assert "Removes lab clab-test-topo." in result.output
        assert "left as it is" in result.output.lower()
        assert "Checks the lab is ours." not in result.output
        assert "Marks it destroyed." not in result.output

    @patch(
        "fabricgym._cli.fabric._destroy_plan_payload",
        side_effect=RuntimeError("docker is not answering"),
    )
    def test_forget_without_a_plan_still_forgets_and_says_why(self, _plan, tmp_path):
        from fabricgym._cli.fabric import fabric_app
        from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

        path = _deployed_file(tmp_path)
        result = runner.invoke(fabric_app, ["cleanup", "-t", str(path), "--forget", "--yes"])
        assert result.exit_code == 0, result.output
        assert "docker is not answering" in result.output
        assert DeployedTopology.load_yaml(path).state == DeploymentState.DESTROYED

    @pytest.mark.parametrize(("answer", "state"), [("n\n", "deployed"), ("y\n", "destroyed")])
    @patch("fabricgym._cli.fabric._destroy_plan_payload", return_value=_PLAN)
    def test_forget_asks_first_without_yes(self, _plan, tmp_path, answer, state):
        from fabricgym._cli.fabric import fabric_app
        from fabricgym._domain.fabric.deployed import DeployedTopology

        path = _deployed_file(tmp_path)
        result = runner.invoke(fabric_app, ["cleanup", "-t", str(path), "--forget"], input=answer)
        assert DeployedTopology.load_yaml(path).state.value == state, result.output

    def test_forget_needs_a_topology(self):
        from fabricgym._cli.fabric import fabric_app

        result = runner.invoke(fabric_app, ["cleanup", "--forget", "--yes"])
        assert result.exit_code == 2
        assert "--forget needs --topology" in result.output

    def test_forget_refuses_a_destroyed_record(self, tmp_path):
        from fabricgym._cli.fabric import fabric_app

        path = _deployed_file(tmp_path, state="destroyed")
        result = runner.invoke(fabric_app, ["cleanup", "-t", str(path), "--forget", "--yes"])
        assert result.exit_code == 1
        assert "already destroyed" in result.output


class TestCleanupForgetPlan:
    @patch("fabricgym._cli.fabric._destroy_plan_payload", return_value=_PLAN)
    def test_the_forget_plan_is_cores_list_of_what_is_left(self, _plan, tmp_path):
        import json

        from fabricgym._cli.fabric import fabric_app
        from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

        path = _deployed_file(tmp_path)
        result = runner.invoke(fabric_app, ["cleanup", "-t", str(path), "--forget", "--plan"])
        assert result.exit_code == 0, result.output
        payload = json.loads(result.stdout)
        assert payload["forget"] is True
        assert [s["action"] for s in payload["steps"]] == ["remove-lab"]
        # A plan touches nothing.
        assert DeployedTopology.load_yaml(path).state == DeploymentState.DEPLOYED

    @patch("fabricgym._cli.fabric._destroy_plan_payload", side_effect=RuntimeError("no docker"))
    def test_a_forget_plan_that_cannot_plan_says_why(self, _plan, tmp_path):
        import json

        from fabricgym._cli.fabric import fabric_app

        path = _deployed_file(tmp_path)
        result = runner.invoke(fabric_app, ["cleanup", "-t", str(path), "--forget", "--plan"])
        assert result.exit_code == 0, result.output
        payload = json.loads(result.stdout)
        # Not a refusal: a forget still goes ahead without a plan.
        assert payload["steps"] == [] and payload["plan_error"] == "no docker"
