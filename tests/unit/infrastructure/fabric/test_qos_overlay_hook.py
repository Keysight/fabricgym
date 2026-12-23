"""The driver supplies the QoS overlay; core passes it to the diff unchanged."""

from __future__ import annotations

import inspect
from unittest.mock import MagicMock, patch

import pytest

from fabricgym._domain.fabric.desired import DesiredQos, NodeDesiredState
from fabricgym._infrastructure.fabric import drift_checker, physical_deployer
from fabricgym._infrastructure.fabric.bound_validation import (
    QosVocabularyUnsupported,
    validate_qos_vocabulary,
)
from fabricgym._infrastructure.fabric.drift_checker import DriftChecker
from fabricgym._infrastructure.fabric.nos.ixos import IxOSAdapter
from fabricgym._infrastructure.fabric.nos.linux import LinuxAdapter
from fabricgym._infrastructure.fabric.nos_adapter import MergeCommandPlan
from fabricgym._infrastructure.fabric.physical_deployer import PhysicalPlatformDeployer
from fabricgym._infrastructure.fabric.state_diff import compute_state_diff as real_diff
from fabricgym.sonic.driver import SONiCDriver
from fabricgym.sonic.qos import flatten_overlay, overlay_for
from tests.unit.infrastructure.fabric.conftest import _with_kind
from tests.unit.infrastructure.fabric.test_desired_state import _bound
from tests.unit.infrastructure.fabric.test_drift_checker import _fake_adapter
from tests.unit.infrastructure.fabric.test_physical_deploy_modes import (
    _fake_adapter as _deploy_adapter,
)
from tests.unit.infrastructure.fabric.test_physical_deploy_modes import (
    _make_bound,
    _make_credential_store,
    _make_platform,
)

pytestmark = pytest.mark.unit

SENTINEL = {"BUFFER_PROFILE|x": {"size": "1"}}


def test_core_modules_do_not_import_sonic_qos() -> None:
    for module in (physical_deployer, drift_checker):
        assert "sonic_qos" not in inspect.getsource(module), module.__name__


def _desired_with_qos() -> NodeDesiredState:
    return NodeDesiredState(
        node="leaf1",
        kind="sonic",
        qos=DesiredQos(profile="roce-lossless", ports=["Ethernet0"], speed_mbps=100000),
    )


def test_sonic_driver_flattens_its_overlay() -> None:
    desired = _desired_with_qos()
    assert desired.qos is not None
    assert SONiCDriver().qos_overlay(desired) == flatten_overlay(overlay_for(desired.qos))


def test_sonic_driver_has_no_overlay_without_qos() -> None:
    assert SONiCDriver().qos_overlay(NodeDesiredState(node="n", kind="sonic")) is None


@pytest.mark.parametrize("adapter", [LinuxAdapter, IxOSAdapter])
def test_drivers_without_qos_return_none(adapter) -> None:
    assert adapter().qos_overlay(_desired_with_qos()) is None


def test_drift_asks_the_driver_once_per_node_and_diffs_its_value() -> None:
    bound = _bound()
    adapter = _fake_adapter({})
    adapter.qos_overlay.return_value = SENTINEL
    adapter.counter_poll_overlay.return_value = None
    live = MagicMock()
    adapter.discover_desired_scope.return_value = live
    with patch.object(drift_checker, "compute_state_diff") as spy:
        spy.side_effect = lambda *a, **k: MagicMock(ops=[])
        DriftChecker().verify_desired(
            bound,
            {"leaf1": MagicMock(), "host1": MagicMock()},
            {
                "leaf1": adapter,
                "host1": adapter,
            },
        )
    assert adapter.qos_overlay.call_count == 2
    assert all(c.kwargs["overlays"] == {"qos": SENTINEL} for c in spy.call_args_list)


@patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
@patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
@patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
def test_deploy_asks_the_driver_once_per_node_and_diffs_its_value(
    mock_executor_cls, mock_get_adapter, mock_drift_cls
) -> None:
    mock_drift_cls.return_value.verify.return_value = {}
    mock_executor_cls.return_value = MagicMock()
    adapter = _deploy_adapter(live_mtu_sequence=[9000, 9000])
    # Empty so the diff stays empty and the deploy completes; identity is what counts.
    overlay: dict = {}
    adapter.qos_overlay.return_value = overlay
    adapter.plan_merge_commands.return_value = MergeCommandPlan(
        pre_commands=[], commands=[], native=None
    )
    mock_get_adapter.return_value = adapter
    deployer = PhysicalPlatformDeployer(
        mapping=_make_platform(), credential_store=_make_credential_store()
    )
    with patch.object(physical_deployer, "compute_state_diff", wraps=real_diff) as spy:
        deployer.deploy(_make_bound(), force=False)
    # Pass 1 is the only call that asks the driver; post-apply verify reuses its value.
    assert adapter.qos_overlay.call_count == 1
    assert spy.call_args_list[0].kwargs["overlays"]["qos"] is overlay


def test_unsupported_vocabulary_is_refused_at_build_naming_node_kind_and_vocabulary(
    acme_registry,
) -> None:
    bound = _with_kind(_bound(), "leaf1", "acme")
    with pytest.raises(QosVocabularyUnsupported) as exc:
        validate_qos_vocabulary(bound)
    msg = str(exc.value)
    assert "leaf1" in msg and "'acme'" in msg and "roce-lossless" in msg


def test_sonic_accepts_its_vocabulary() -> None:
    validate_qos_vocabulary(_bound())


def test_sonic_vm_requesting_qos_is_refused_at_build() -> None:
    bound = _with_kind(_bound(), "leaf1", "sonic-vm")
    with pytest.raises(QosVocabularyUnsupported) as exc:
        validate_qos_vocabulary(bound)
    msg = str(exc.value)
    assert "leaf1" in msg and "'sonic-vm'" in msg and "roce-lossless" in msg


class TestQosGateCallSites:
    """Every path that accepts a bound runs the vocabulary gate."""

    def test_physical_deploy_runs_the_check(self) -> None:
        from tests.unit.infrastructure.fabric import test_physical_deploy_modes as modes

        deployer = PhysicalPlatformDeployer(
            mapping=modes._make_platform(), credential_store=modes._make_credential_store()
        )
        with patch(
            "fabricgym._infrastructure.fabric.bound_validation.validate_qos_vocabulary",
            side_effect=QosVocabularyUnsupported("refused"),
        ):
            with pytest.raises(QosVocabularyUnsupported, match="refused"):
                deployer.deploy(modes._make_bound(), force=False)

    def test_containerlab_deploy_refuses_qos_on_sonic_vm(self) -> None:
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
        bound = modes._make_bound(kind="sonic-vm")
        nodes = [n.model_copy(update={"qos": "roce-lossless"}) for n in bound.nodes]
        bound = bound.model_copy(update={"platform": "containerlab", "nodes": nodes})
        with pytest.raises(QosVocabularyUnsupported, match="kind 'sonic-vm' does not"):
            NewContainerlabDeployer(mapping).deploy(bound)

    def test_fabric_build_refuses_qos_on_sonic_vm(self, tmp_path, monkeypatch) -> None:
        from pathlib import Path

        from typer.testing import CliRunner

        from fabricgym._cli.fabric import fabric_app
        from tests.fabric_paths_helpers import pin, pinned_paths

        repo_fabric = Path(__file__).resolve().parents[4] / "fabric"
        fabric = tmp_path / "fabric"
        (fabric / "specs").mkdir(parents=True)
        (fabric / "sites").mkdir()
        src = repo_fabric / "examples" / "containerlab-sonic-vm-frr.yaml"
        spec = src.read_text().replace("fabric: containerlab-sonic-vm-frr", "fabric: f")
        spec = spec.replace(
            "leaf:  { nos: sonic-vm,", "leaf:  { nos: sonic-vm, qos: roce-lossless,"
        )
        assert "qos: roce-lossless" in spec
        (fabric / "specs" / "f.yaml").write_text(spec)
        (fabric / "sites" / "s.yaml").write_text("site: s\nwhere: containerlab\n")
        monkeypatch.chdir(tmp_path)
        pin(monkeypatch, pinned_paths(repo_fabric, fabric))
        result = CliRunner().invoke(fabric_app, ["build", "f", "--site", "s"])
        assert result.exit_code != 0
        out = " ".join(result.output.split())
        assert "does not implement the qos vocabulary 'roce-lossless'" in out
