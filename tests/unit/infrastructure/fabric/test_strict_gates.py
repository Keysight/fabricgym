"""Strict-convergence gates ask the driver, not a list of kinds."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from fabricgym._cli.fabric import fabric_app
from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState
from fabricgym._infrastructure.fabric.bound_validation import (
    StrictConvergenceUnsupported,
    validate_strict_convergence,
)
from fabricgym._infrastructure.fabric.fabric_checks import BandwidthProbe
from tests.unit.cli import test_fabric_deploy_guards as guards
from tests.unit.infrastructure.fabric.conftest import _with_kind
from tests.unit.infrastructure.fabric.test_desired_state import _bound

pytestmark = pytest.mark.unit

runner = CliRunner()


def _strict(bound, name):
    nodes = [
        n.model_copy(update={"convergence": "strict"}) if n.name == name else n for n in bound.nodes
    ]
    return bound.model_copy(update={"nodes": nodes})


def test_strict_node_on_a_kind_without_strict_is_refused_at_build(bare_registry):
    bound = _strict(_with_kind(_bound(), "leaf1", "bare"), "leaf1")
    with pytest.raises(StrictConvergenceUnsupported) as exc:
        validate_strict_convergence(bound)
    assert str(exc.value) == (
        "node 'leaf1': strict convergence needs a driver that supports it; kind 'bare' does not"
    )


def test_strict_on_a_desired_state_only_driver_is_accepted(acme_registry):
    # Core's generic forced convergence honours strict; it is not silently dropped.
    validate_strict_convergence(_strict(_with_kind(_bound(), "leaf1", "acme"), "leaf1"))


def test_strict_sonic_node_is_accepted():
    validate_strict_convergence(_strict(_bound(), "leaf1"))


def test_permissive_node_on_any_kind_is_accepted(acme_registry):
    validate_strict_convergence(_with_kind(_bound(), "leaf1", "acme"))


def test_site_wide_strict_does_not_refuse_hosts():
    bound = _bound()
    nodes = [n.model_copy(update={"convergence": "strict"}) for n in bound.nodes]
    validate_strict_convergence(bound.model_copy(update={"nodes": nodes}))


class TestStrictCliGates:
    def _invoke(self, tmp_path, monkeypatch, *args, **bound_kw):
        monkeypatch.chdir(tmp_path)
        G = guards.TestFabricDeployGuards
        G._platform_dir(tmp_path)
        bound_path = G._write_bound(tmp_path, **bound_kw)
        out = tmp_path / "fabric" / "deployed" / "test.yaml"
        with (
            patch("fabricgym._cli.fabric._load_deployer") as mock_load,
            patch("fabricgym._cli.fabric._check_connectivity", return_value=True),
            patch(
                "fabricgym._cli.fabric._probe_bandwidth",
                return_value=BandwidthProbe(None, "not measured"),
            ),
        ):
            mock_load.return_value.deploy.return_value = DeployedTopology(
                name="test",
                state=DeploymentState.DEPLOYED,
                platform="physical",
                nodes=[],
                links=[],
                platform_stash={},
            )
            result = runner.invoke(
                fabric_app,
                ["deploy", "--topology", str(bound_path), "--output", str(out), *args],
            )
        return result

    def test_warn_counts_only_strict_capable_kinds(self, tmp_path, monkeypatch, acme_registry):
        r = self._invoke(tmp_path, monkeypatch, convergence="strict", kind="acme")
        assert r.exit_code == 0, r.output
        assert "NOTE: strict convergence" not in r.output

    def test_rebless_guard_counts_only_strict_capable_kinds(
        self,
        tmp_path,
        monkeypatch,
        acme_registry,
    ):
        r = self._invoke(
            tmp_path, monkeypatch, "--rebless-baseline", convergence="strict", kind="acme"
        )
        assert r.exit_code == 1
        assert "no strict-convergence nodes" in r.output


class TestDeployBackstop:
    """A bound that skipped `fabric build` is refused at deploy too."""

    def test_physical_deploy_runs_the_strict_check(self, acme_registry):
        from fabricgym._infrastructure.fabric.physical_deployer import PhysicalPlatformDeployer
        from tests.unit.infrastructure.fabric import test_physical_deploy_modes as modes

        deployer = PhysicalPlatformDeployer(
            mapping=modes._make_platform(), credential_store=modes._make_credential_store()
        )
        with patch(
            "fabricgym._infrastructure.fabric.bound_validation.validate_strict_convergence",
            side_effect=StrictConvergenceUnsupported("refused"),
        ):
            with pytest.raises(StrictConvergenceUnsupported, match="refused"):
                deployer.deploy(modes._make_bound(convergence="strict", kind="acme"), force=False)

    def test_containerlab_deploy_refuses_strict_sonic_vm(self):
        from fabricgym._domain.fabric.platform import AddressingConfig, PlatformMapping
        from fabricgym._infrastructure.fabric.containerlab_deployer import (
            NewContainerlabDeployer,
        )
        from tests.platform_helpers import ROLE_DEFAULTS
        from tests.unit.infrastructure.fabric import test_physical_deploy_modes as modes

        mapping = PlatformMapping(
            role_defaults=ROLE_DEFAULTS,
            name="containerlab",
            addressing=AddressingConfig(source="none"),
            kind_mappings={},
        )
        bound = modes._make_bound(convergence="strict", kind="sonic-vm").model_copy(
            update={"platform": "containerlab"}
        )
        with pytest.raises(StrictConvergenceUnsupported, match="kind 'sonic-vm' does not"):
            NewContainerlabDeployer(mapping).deploy(bound)


def test_fabric_build_refuses_a_strict_switch_whose_kind_lacks_strict(tmp_path, monkeypatch):
    from pathlib import Path

    from tests.fabric_paths_helpers import pin, pinned_paths

    repo_fabric = Path(__file__).resolve().parents[4] / "fabric"
    fabric = tmp_path / "fabric"
    (fabric / "specs").mkdir(parents=True)
    (fabric / "sites").mkdir()
    src = repo_fabric / "examples" / "containerlab-sonic-vm-frr.yaml"
    (fabric / "specs" / "f.yaml").write_text(
        src.read_text().replace("fabric: containerlab-sonic-vm-frr", "fabric: f")
    )
    (fabric / "sites" / "s.yaml").write_text("site: s\nwhere: containerlab\nconvergence: strict\n")
    monkeypatch.chdir(tmp_path)
    pin(monkeypatch, pinned_paths(repo_fabric, fabric))
    result = runner.invoke(fabric_app, ["build", "f", "--site", "s"])
    assert result.exit_code != 0
    assert "strict convergence needs a driver that supports it; kind 'sonic-vm' does not" in (
        " ".join(result.output.split())
    )
