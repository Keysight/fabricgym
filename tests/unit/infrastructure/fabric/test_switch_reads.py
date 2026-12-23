"""Switch reads: every shipped driver defaults to NotSupportedByDriver; node_driver opens and closes a node's session."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml

from fabricgym import fabric
from fabricgym._application.fabric_resolver import load_platform_mapping
from fabricgym._config.fabric_paths import FabricNameNotFound, load_fabric_paths
from fabricgym._domain.fabric.credentials import CredentialStore, PasswordCredential
from fabricgym._domain.fabric.deployed import (
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.fabric.nos_adapter import NotSupportedByDriver, get_adapter
from fabricgym.sonic.driver import SONiCDriver
from tests.unit.infrastructure.fabric.helpers import make_credential_store

pytestmark = pytest.mark.unit

_CALLS: list[tuple[str, tuple[Any, ...]]] = [
    ("set_admin_state", (["Ethernet0"], False)),
    ("oper_state", (["Ethernet0"],)),
    ("bundles_of", (["Ethernet0"],)),
    ("ecn_marking", (["Ethernet0"], 3)),
    ("set_ecn_mark_all", (["Ethernet0"], 3)),
    ("restore_ecn_marking", (["Ethernet0"], 3, {})),
    ("tx_octets", (["Ethernet0"],)),
    ("counter_poll_intervals", ()),
    ("routing_summary", (["10.0.0.0/24"],)),
    ("ecmp_width", ()),
    ("port_mtus", (["Ethernet0"],)),
    ("ntp_synced", ()),
]


@pytest.mark.parametrize("kind", ["linux", "ixos"])
@pytest.mark.parametrize(("method", "args"), _CALLS)
def test_a_driver_without_the_read_names_it(kind: str, method: str, args: tuple[Any, ...]) -> None:
    driver = get_adapter(kind)
    with pytest.raises(NotSupportedByDriver) as err:
        getattr(driver, method)(MagicMock(), *args)
    assert err.value.method == method


def test_default_bundles_of_not_supported() -> None:
    with pytest.raises(NotSupportedByDriver) as err:
        fabric.SwitchReadsDefault().bundles_of(None, ["x"])  # type: ignore[arg-type]
    assert err.value.method == "bundles_of"


def test_read_values_are_frozen_with_the_documented_fields() -> None:
    now = datetime.now(UTC)
    state = fabric.PortState(port="Ethernet0", admin_up=True, oper_up=False)
    with pytest.raises(AttributeError):
        state.admin_up = False  # type: ignore[misc]
    assert fabric.AdminChange(port="p", completed_at=now).completed_at is now
    assert fabric.OctetReading(port="p", tx_octets=5, read_at=now).tx_octets == 5
    intervals = fabric.CounterPollIntervals(
        port_ms=1000, queue_watermark_ms=None, pg_watermark_ms=None
    )
    assert intervals.queue_watermark_ms is None
    summary = fabric.RoutingSummary(
        sessions=(fabric.BgpSession(peer="10.0.0.1", state="Established"),),
        installed_next_hops={"10.0.0.0/24": 4},
    )
    assert summary.sessions[0].state == "Established"
    assert fabric.PortMtu(port="p", ip_mtu=None, max_frame=9216).max_frame == 9216
    assert fabric.NtpStatus(synced=False, offset_ms=None).offset_ms is None


def _deployed(
    kind: str = "sonic",
    *,
    vrf: str | None = "mgmt",
    executor_type: str = "ssh",
    control_address: str = "192.0.2.9",
    host: str | None = "192.0.2.1",
    platform: str = "physical",
) -> DeployedTopology:
    data: dict[str, Any] = {"type": executor_type, "credential_ref": "host-cred"}
    if host:
        data["host"] = host
    if vrf:
        data["vrf"] = vrf
    node = DeployedNode(
        name="sw1",
        role=NodeRole.LEAF,
        tier=0,
        profile="p",
        kind=kind,
        nos_version="",
        control_address=control_address,
        interfaces=[],
        executor=ExecutorConfig.model_validate(data),
    )
    return DeployedTopology(
        name="t", state=DeploymentState.DEPLOYED, platform=platform, nodes=[node], links=[]
    )


class _Session:
    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _driver() -> MagicMock:
    driver = MagicMock()
    driver.open_session.side_effect = lambda **kw: _Session(**kw)
    return driver


def test_node_driver_yields_the_registry_driver_and_closes_the_session() -> None:
    driver = _driver()
    with patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter") as get:
        get.return_value = driver
        with fabric.node_driver(_deployed(), "sw1", make_credential_store()) as (got, session):
            assert got is driver
            assert not session.closed  # type: ignore[attr-defined]
        get.assert_called_once_with("sonic")
    assert session.closed  # type: ignore[attr-defined]
    assert session.kwargs == {  # type: ignore[attr-defined]
        "host": "192.0.2.9",
        "credential": make_credential_store()["host-cred"],
        "vrf": "mgmt",
    }


def test_node_driver_closes_the_session_when_the_body_raises() -> None:
    driver = _driver()
    with patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter") as get:
        get.return_value = driver
        with pytest.raises(RuntimeError, match="boom"):
            with fabric.node_driver(_deployed(), "sw1", make_credential_store()) as (_, session):
                raise RuntimeError("boom")
    assert session.closed  # type: ignore[attr-defined]


def test_node_driver_names_an_unknown_node() -> None:
    with pytest.raises(ValueError, match=r"no node 'nope'.*sw1"):
        with fabric.node_driver(_deployed(), "nope", make_credential_store()):
            pass


def test_node_driver_refuses_a_node_fabricgym_never_logs_in_to() -> None:
    with pytest.raises(ValueError, match="ixos"):
        with fabric.node_driver(
            _deployed("ixos", executor_type="ixos"), "sw1", make_credential_store()
        ):
            pass


def test_node_driver_names_a_missing_credential() -> None:
    from fabricgym._domain.fabric.credentials import CredentialStore

    with pytest.raises(ValueError, match="host-cred"):
        with fabric.node_driver(_deployed(), "sw1", CredentialStore({})):
            pass


def test_node_driver_names_a_node_with_no_control_address() -> None:
    topology = _deployed(control_address="", host=None)
    with pytest.raises(ValueError, match="sw1.*no control address"):
        with fabric.node_driver(topology, "sw1", make_credential_store()):
            pass


def test_a_failed_close_does_not_replace_the_bodys_error() -> None:
    driver = _driver()
    with patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter") as get:
        get.return_value = driver
        with pytest.raises(RuntimeError, match="boom"):
            with fabric.node_driver(_deployed(), "sw1", make_credential_store()) as (_, session):
                session.close = MagicMock(side_effect=OSError("dead"))  # type: ignore[method-assign]
                raise RuntimeError("boom")


def _clab(kind: str) -> DeployedTopology:
    return _deployed(kind, executor_type="docker", host=None, vrf=None, platform="containerlab")


_REPO = Path(__file__).resolve().parents[4]


def _shipped_vm_login() -> dict[str, Any]:
    data = yaml.safe_load(
        (_REPO / "fabricgym" / "sonic" / "data" / "kind_mappings.yaml").read_text()
    )
    login: dict[str, Any] = data["containerlab"]["sonic-vm"]["ssh"]
    return login


def test_node_driver_reaches_the_shipped_clab_vm_kind_with_its_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Default read_dirs: the library's fabric dir, from an isolated workspace.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FABRICGYM_BOOTSTRAP_DIR", str(tmp_path / "bootstrap"))
    (tmp_path / "fabric").symlink_to(_REPO / "fabric")
    monkeypatch.setattr(
        "fabricgym._application.fabric_facade.load_fabric_paths",
        lambda: load_fabric_paths(tmp_path),
    )
    login = _shipped_vm_login()
    with fabric.node_driver(_clab("sonic-vm"), "sw1", CredentialStore({})) as (driver, session):
        assert isinstance(driver, SONiCDriver)
        assert session.host == "192.0.2.9"  # type: ignore[attr-defined]
        assert session._credential == PasswordCredential(  # type: ignore[attr-defined]
            username=login["username"], password=login["password"]
        )
        assert session._vrf is None  # type: ignore[attr-defined]


def test_node_driver_refuses_the_shipped_clab_exec_kind() -> None:
    shipped = load_platform_mapping("containerlab", [_REPO / "fabric"]).kind_mappings["sonic"]
    assert shipped.config_method == "exec"
    with pytest.raises(ValueError, match="sw1.*'sonic'.*containerlab exec node; no driver session"):
        with fabric.node_driver(
            _clab("sonic"), "sw1", CredentialStore({}), read_dirs=[_REPO / "fabric"]
        ):
            pass


def test_node_driver_names_a_kind_the_platform_has_no_mapping_for() -> None:
    with pytest.raises(
        ValueError, match="sw1.*'no-such-kind'.*no kind mapping on platform 'containerlab'"
    ):
        with fabric.node_driver(
            _clab("no-such-kind"), "sw1", CredentialStore({}), read_dirs=[_REPO / "fabric"]
        ):
            pass


def test_node_driver_names_a_platform_file_that_is_missing() -> None:
    topology = _clab("sonic-vm").model_copy(update={"platform": "no-such-platform"})
    with pytest.raises(FabricNameNotFound):
        with fabric.node_driver(topology, "sw1", CredentialStore({}), read_dirs=[_REPO / "fabric"]):
            pass
