"""A deploy stamps `deployed_at` into the deployed topology; cleanup keeps it."""

import json
from unittest.mock import MagicMock, patch

from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState
from fabricgym._infrastructure.fabric.containerlab_deployer import NewContainerlabDeployer
from tests.unit.infrastructure.fabric.helpers import clab_platform
from tests.unit.infrastructure.fabric.test_containerlab_deployer import (
    _make_simple_bound,
    _stamp,
)

_INSPECT = json.dumps(
    {
        "containers": [
            {"name": f"clab-test-{n}", "container_id": f"id{n}", "ipv4_address": f"172.20.0.{i}/16"}
            for i, n in enumerate(["spine1", "leaf1", "host1"], start=2)
        ]
    }
)


def _deploy() -> DeployedTopology:
    with patch("fabricgym._infrastructure.fabric.containerlab_deployer.subprocess") as sp:
        sp.run.side_effect = [MagicMock(returncode=0), MagicMock(returncode=0, stdout=_INSPECT)]
        return NewContainerlabDeployer(mapping=clab_platform()).deploy(_stamp(_make_simple_bound()))


def test_deploy_sets_deployed_at(tmp_path):
    deployed = _deploy()

    assert deployed.deployed_at is not None
    assert deployed.deployed_at.endswith("+00:00")
    path = tmp_path / "f1@s1.yaml"
    deployed.save_yaml(path)
    assert DeployedTopology.load_yaml(path).deployed_at == deployed.deployed_at


def test_cleanup_keeps_deployed_at(tmp_path):
    deployed = _deploy()
    stamp = deployed.deployed_at
    path = tmp_path / "f1@s1.yaml"
    deployed.save_yaml(path)

    loaded = DeployedTopology.load_yaml(path)
    loaded.mark_destroyed("cleanup_command", path)

    again = DeployedTopology.load_yaml(path)
    assert again.state == DeploymentState.DESTROYED
    assert again.deployed_at == stamp
