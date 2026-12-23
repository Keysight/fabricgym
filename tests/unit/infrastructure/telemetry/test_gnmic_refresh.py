"""Tests for GnmicAdapter.refresh() — attached-mode write + restart + verify."""

from __future__ import annotations

import stat
import subprocess
from pathlib import Path

import pytest

from fabricgym._domain.fabric.credentials import CredentialStore, GnmiMtlsCredential
from fabricgym._domain.fabric.deployed import DeployedNode, ExecutorConfig
from fabricgym._domain.fabric.gnmi import GnmiConfig, GnmiTlsMode
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.telemetry import gnmic as gnmic_mod
from fabricgym._infrastructure.telemetry.docker_manager import TelemetryError
from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter
from fabricgym.sonic import telemetry as sonic_telemetry


def make_sonic_node(name: str = "sw1", gnmi: GnmiConfig | None = None) -> DeployedNode:
    """Smallest physical-SONiC DeployedNode, matching the pattern in
    test_gnmic_resolver.py / test_gnmic_container_mounts.py."""
    return DeployedNode(
        name=name,
        role=NodeRole.LEAF,
        tier=0,
        profile="p",
        kind="sonic",
        nos_version="20241211",
        fabric_ip=None,
        control_address="192.0.2.10",
        interfaces=[],
        executor=ExecutorConfig(type="ssh"),
        gnmi=gnmi,
    )


def make_mtls_node(name: str = "sw1") -> DeployedNode:
    return make_sonic_node(
        name=name,
        gnmi=GnmiConfig(
            port=50051,
            tls_mode=GnmiTlsMode.MTLS_VERIFY,
            credential_ref="lab",
        ),
    )


# Distinct per-file content so staging tests can catch a copy-source mixup
# (e.g. writing the CA path's bytes into the client cert's staged file).
_CLIENT_CERT_CONTENT = b"placeholder-client-cert-bytes"
_CLIENT_KEY_CONTENT = b"placeholder-client-key-bytes"
_CA_CERT_CONTENT = b"placeholder-ca-cert-bytes"


def make_credential_store(tmp_path: Path) -> CredentialStore:
    """CredentialStore whose cert/key/ca files actually exist on disk —
    _stage_attached_certs copies real files via shutil.copy2. Each file
    holds distinct content so tests can verify the copy landed the right
    bytes at the right destination, not just that some file exists."""
    client_cert = tmp_path / "client.cer"
    client_key = tmp_path / "client.key"
    ca_cert = tmp_path / "ca.cer"
    client_cert.write_bytes(_CLIENT_CERT_CONTENT)
    client_key.write_bytes(_CLIENT_KEY_CONTENT)
    ca_cert.write_bytes(_CA_CERT_CONTENT)
    return CredentialStore(
        {
            "lab": GnmiMtlsCredential(
                client_cert_path=str(client_cert),
                client_key_path=str(client_key),
                ca_cert_path=str(ca_cert),
            )
        }
    )


@pytest.fixture(autouse=True)
def _stub_oid_resolution(monkeypatch):
    """generate_config() on kind="sonic" performs live gnmic Get calls to
    resolve port/queue OIDs; stub both the way the existing gnmic tests do."""
    monkeypatch.setattr(
        sonic_telemetry, "_resolve_port_oids", lambda *a, **k: {"Ethernet0": "oid:0x1"}
    )
    monkeypatch.setattr(sonic_telemetry, "_resolve_queue_oids", lambda *a, **k: {})


@pytest.fixture
def restart_recorder(monkeypatch):
    """Capture docker restart argv; report success."""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(gnmic_mod.subprocess, "run", fake_run)
    return calls


@pytest.fixture
def fresh_samples_ok(monkeypatch):
    monkeypatch.setattr(gnmic_mod, "_wait_for_fresh_samples", lambda *a, **k: None)


def test_refresh_writes_config_into_dir(tmp_path, restart_recorder, fresh_samples_ok):
    devices = [make_sonic_node()]
    adapter = GnmicAdapter()
    config_path = adapter.refresh(devices, tmp_path, container_name="test-gnmic")
    assert config_path == tmp_path / "gnmic.yaml"
    assert config_path.exists()


def test_refresh_restarts_named_container(tmp_path, restart_recorder, fresh_samples_ok):
    devices = [make_sonic_node()]
    GnmicAdapter().refresh(devices, tmp_path, container_name="test-gnmic")
    assert ["docker", "restart", "test-gnmic"] in restart_recorder


def test_refresh_stages_mtls_certs(tmp_path, restart_recorder, fresh_samples_ok):
    """MTLS_VERIFY nodes get all three files staged, with the copied bytes
    matching their source file (not e.g. the CA content landing in the
    client cert slot), and the private key locked down to 0600."""
    devices = [make_mtls_node()]
    store = make_credential_store(tmp_path)
    GnmicAdapter().refresh(devices, tmp_path / "shared", credential_store=store)
    staged = tmp_path / "shared" / "gnmi-certs" / devices[0].name

    assert (staged / "client.cer").read_bytes() == _CLIENT_CERT_CONTENT
    assert (staged / "client.key").read_bytes() == _CLIENT_KEY_CONTENT
    assert (staged / "ca.cer").read_bytes() == _CA_CERT_CONTENT

    key_mode = stat.S_IMODE((staged / "client.key").stat().st_mode)
    assert key_mode == 0o600


def test_refresh_wraps_failed_restart_in_telemetry_error(tmp_path, monkeypatch, fresh_samples_ok):
    def fake_run(cmd, **kwargs):
        raise subprocess.CalledProcessError(
            returncode=1, cmd=cmd, output="", stderr="Error: No such container: test-gnmic"
        )

    monkeypatch.setattr(gnmic_mod.subprocess, "run", fake_run)
    devices = [make_sonic_node()]
    with pytest.raises(TelemetryError, match="No such container: test-gnmic"):
        GnmicAdapter().refresh(devices, tmp_path, container_name="test-gnmic")


def test_wait_for_fresh_samples_success(monkeypatch):
    body = b'# HELP ...\nfabricgym_iface_in_octets{iface="Ethernet0"} 123\n'

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return body

    monkeypatch.setattr(gnmic_mod.urllib.request, "urlopen", lambda *a, **k: FakeResponse())
    gnmic_mod._wait_for_fresh_samples("http://x:9116/metrics", 1.0, "test-gnmic")


def test_wait_for_fresh_samples_timeout_raises(monkeypatch):
    monkeypatch.setattr(
        gnmic_mod.urllib.request,
        "urlopen",
        lambda *a, **k: (_ for _ in ()).throw(OSError("refused")),
    )
    monkeypatch.setattr(
        "fabricgym._infrastructure.telemetry.verification.recent_gnmic_logs",
        lambda container_name, lines=30: "(fake logs)",
    )
    with pytest.raises(TelemetryError, match="fresh"):
        gnmic_mod._wait_for_fresh_samples("http://x:9116/metrics", 0.1, "test-gnmic")
