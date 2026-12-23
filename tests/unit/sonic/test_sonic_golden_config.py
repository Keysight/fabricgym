"""SONiC's generated gnmic config is pinned byte for byte.

The goldens in ``golden/`` were written by core's ``generate_config`` before
SONiC's builder moved from core into ``fabricgym.sonic``, so they hold the
move to "nothing changed". The test reaches the builder only through core's
public path and fakes the ``gnmic get`` subprocess, so it does not depend on
where the builder or its OID resolution live; it also pins the argv of every
``gnmic get`` the builder runs.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from fabricgym._domain.fabric.credentials import CredentialStore, GnmiMtlsCredential
from fabricgym._domain.fabric.deployed import DeployedInterface, DeployedNode, ExecutorConfig
from fabricgym._domain.fabric.gnmi import GnmiConfig, GnmiTlsMode
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter

pytestmark = pytest.mark.unit

GOLDEN_DIR = Path(__file__).parent / "golden"

# Per device address: the port and queue name maps its COUNTERS_DB answers
# with. OIDs repeat across switches (the builder dedups them), queues on
# ports the topology does not declare are filtered out, and keys that are not
# `port:index` are skipped.
_PORT_MAPS = {
    "192.0.2.1": {"Ethernet0": "oid:0x1000000000002", "Ethernet8": "oid:0x1000000000003"},
    "192.0.2.2": {"Ethernet0": "oid:0x1000000000002", "Ethernet4": "oid:0x1000000000004"},
    "192.0.2.3": {"Ethernet0": "oid:0x1000000000002"},
    "172.20.20.4": {"Ethernet0": "oid:0x1000000000002", "Ethernet4": "oid:0x1000000000004"},
}
_QUEUE_MAPS = {
    "192.0.2.1": {
        "Ethernet0:0": "oid:0x15000000000010",
        "Ethernet0:3": "oid:0x15000000000013",
        "Ethernet8:3": "oid:0x15000000000083",
        "Ethernet96:3": "oid:0x15000000000963",
        "garbage": "oid:0x15000000000999",
    },
    "192.0.2.2": {
        "Ethernet0:3": "oid:0x15000000000013",
        "Ethernet4:4": "oid:0x15000000000044",
    },
    "192.0.2.3": {"Ethernet0:3": "oid:0x15000000000013"},
    "172.20.20.4": {"Ethernet0:3": "oid:0x15000000000013"},
}


class _FakeGnmic:
    """Stands in for ``subprocess.run(["gnmic", ..., "get", ...])``."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert cmd[0] == "gnmic", cmd
        self.calls.append(list(cmd))
        host = cmd[cmd.index("-a") + 1].rsplit(":", 1)[0]
        table = cmd[cmd.index("--path") + 1]
        maps = {"COUNTERS_PORT_NAME_MAP": _PORT_MAPS, "COUNTERS_QUEUE_NAME_MAP": _QUEUE_MAPS}
        payload = [{"updates": [{"values": {table: maps[table][host]}}]}]
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")


def _node(
    name: str,
    kind: str,
    address: str,
    ports: list[str],
    gnmi: GnmiConfig | None = None,
    role: NodeRole = NodeRole.LEAF,
) -> DeployedNode:
    return DeployedNode(
        name=name,
        role=role,
        tier=1,
        profile="test",
        kind=kind,
        nos_version="latest",
        fabric_ip="10.0.0.1",
        control_address=address,
        interfaces=[
            DeployedInterface(name=p, ip=None, prefix_len=None, peer="h1", peer_port="p1")
            for p in ports
        ],
        executor=ExecutorConfig.model_validate({"type": "ssh"}),
        gnmi=gnmi,
    )


def _store() -> CredentialStore:
    return CredentialStore(
        {
            "lab": GnmiMtlsCredential(
                client_cert_path="/etc/lab/client.cer",
                client_key_path="/etc/lab/client.key",
                ca_cert_path="/etc/lab/ca.cer",
            )
        }
    )


def _devices(case: str) -> list[DeployedNode]:
    if case.startswith("sonic-vm"):
        return [_node("Leaf1", "sonic-vm", "172.20.20.4", ["Ethernet0", "Ethernet4"])]
    return [
        _node("spine1", "sonic", "192.0.2.1", ["Ethernet0", "Ethernet8"], role=NodeRole.SPINE),
        _node(
            "Leaf1",
            "sonic",
            "192.0.2.2",
            ["Ethernet0", "Ethernet4"],
            gnmi=GnmiConfig(port=50051, tls_mode=GnmiTlsMode.SKIP_VERIFY),
        ),
        _node(
            "leaf2",
            "sonic",
            "192.0.2.3",
            ["Ethernet0"],
            gnmi=GnmiConfig(port=9339, tls_mode=GnmiTlsMode.MTLS_VERIFY, credential_ref="lab"),
        ),
    ]


CASES = ["sonic-on-change", "sonic-sample", "sonic-vm-on-change"]


def generate(case: str, tmp_path: Path) -> tuple[str, list[list[str]]]:
    """The YAML ``generate_config`` writes for the case, and its gnmic argvs."""
    fake = _FakeGnmic()
    mode = "sample" if case.endswith("sample") else "on-change"
    with (
        patch.object(subprocess, "run", fake),
        patch("fabricgym._config.settings.get_settings") as settings,
    ):
        settings.return_value.telemetry.gnmi_stream_mode = mode
        path = GnmicAdapter().generate_config(
            _devices(case), tmp_path / f"{case}.yaml", credential_store=_store()
        )
    return path.read_text(), fake.calls


@pytest.mark.parametrize("case", CASES)
def test_the_generated_config_is_unchanged(case: str, tmp_path: Path) -> None:
    text, calls = generate(case, tmp_path)
    assert text == (GOLDEN_DIR / f"{case}.yaml").read_text()
    assert calls == json.loads((GOLDEN_DIR / f"{case}.gnmic-calls.json").read_text())
