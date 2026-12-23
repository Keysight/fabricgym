"""Driver-owned node sessions: adapters open them, core never builds SSH executors."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from fabricgym._domain.fabric.bound import BoundNode, BoundTopology
from fabricgym._domain.fabric.credentials import PasswordCredential
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.fabric import managed_ssh
from fabricgym._infrastructure.fabric.managed_ssh import ManagedSSHExecutor
from fabricgym._infrastructure.fabric.nos_adapter import get_adapter
from fabricgym._infrastructure.fabric.physical_deployer import build_node_executors
from tests.unit.infrastructure.fabric.helpers import make_credential_store

pytestmark = pytest.mark.unit

_CRED = PasswordCredential(username="admin", password="secret")


@pytest.mark.parametrize("kind", ["sonic", "linux", "ixos"])
def test_ssh_drivers_open_a_managed_ssh_executor(kind: str) -> None:
    session = get_adapter(kind).open_session(host="h", credential=_CRED, vrf="mgmt")
    assert isinstance(session, ManagedSSHExecutor)
    assert session.host == "h"
    assert session._credential is _CRED
    assert session._vrf == "mgmt"
    assert session._client is None  # opening a session does not connect
    session.close()


class _RecordingSession:
    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _bound() -> BoundTopology:
    node = BoundNode(
        name="sw1",
        role=NodeRole.LEAF,
        tier=0,
        group="g",
        profile="p",
        kind="sonic",
        nos_version="",
        interfaces=[],
        global_config=[],
        interface_config={},
        defaults={},
        credential_ref="host-cred",
        host="192.0.2.1",
        control_address="192.0.2.9",
        vrf="mgmt",
    )
    return BoundTopology(
        name="t", template="flat", params={}, platform="physical", nodes=[node], links=[]
    )


def test_deployer_uses_the_drivers_session_not_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*_a: object, **_k: object) -> None:
        raise AssertionError("core constructed a ManagedSSHExecutor")

    monkeypatch.setattr(managed_ssh, "ManagedSSHExecutor", _forbidden)
    driver = MagicMock()
    driver.open_session.side_effect = lambda **kw: _RecordingSession(**kw)
    with patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter") as get:
        get.return_value = driver
        executors, adapters = build_node_executors(_bound(), make_credential_store())
    assert adapters["sw1"] is driver
    session = executors["sw1"]
    assert isinstance(session, _RecordingSession)
    assert session.kwargs == {
        "host": "192.0.2.9",
        "credential": make_credential_store()["host-cred"],
        "vrf": "mgmt",
    }


@pytest.mark.parametrize("kind", ["sonic", "linux", "ixos"])
def test_ssh_drivers_refuse_a_non_ssh_credential(kind: str) -> None:
    from fabricgym._domain.fabric.credentials import GnmiMtlsCredential

    cred = GnmiMtlsCredential(client_cert_path="/c", client_key_path="/k")
    with pytest.raises(ValueError, match=rf"{kind} driver.*GnmiMtlsCredential"):
        get_adapter(kind).open_session(host="h", credential=cred, vrf=None)
