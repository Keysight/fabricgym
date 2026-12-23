"""Unit tests for gnmic gNMI adapter."""

from unittest.mock import patch

import pytest
import yaml

from fabricgym._domain.fabric.deployed import (
    DeployedNode,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole
from tests.unit.fake_docker import FakeContainer, FakeDocker
from tests.unit.infrastructure.telemetry.helpers import make_node


@pytest.fixture
def get_only_devices():
    """Nodes of a Get-only kind (polling mode - no Subscribe support)."""
    return [
        make_node("leaf1", "getonly-vs", "172.20.20.4"),
        make_node("leaf2", "getonly-vs", "172.20.20.5"),
    ]


@pytest.fixture
def subscribe_devices():
    """Devices with full gNMI Subscribe support."""
    return [
        make_node("leaf1", "ceos", "172.20.20.4"),
    ]


@pytest.fixture(autouse=True)
def _stub_resolve_queue_oids():
    """Default-stub the queue OID resolver — most tests don't exercise it.
    Tests that want queue OID behavior should override via their own patch."""
    from fabricgym.sonic import telemetry as sonic_telemetry

    with patch.object(sonic_telemetry, "_resolve_queue_oids", return_value={}):
        yield


class TestGnmicAdapter:
    def test_recognizes_physical_sonic(self):
        """kind='sonic' (physical SONiC) is gNMI-capable and uses subscribe
        mode: a single COUNTERS_DB subscription carries interface, PFC and
        queue counters (see
        docs/site/contributing/design/telemetry.md#why-counters-db)."""
        from fabricgym._infrastructure.fabric.nos_registry import default_nos_registry

        profile = default_nos_registry().telemetry_profile("sonic")
        assert profile is not None and (profile.port, profile.subscribe) == (8080, True)

    def test_physical_sonic_uses_subscribe_config(self, tmp_path):
        """Physical SONiC generates a subscribe config with a single
        COUNTERS_DB subscription and event-processors. See
        fabricgym.sonic.telemetry.build_subscribe_config for shape."""
        from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter

        adapter = GnmicAdapter()
        sonic_path = tmp_path / "sonic.yaml"
        from fabricgym.sonic import telemetry as sonic_telemetry

        with patch.object(
            sonic_telemetry, "_resolve_port_oids", return_value={"Ethernet0": "oid:0xabc"}
        ):
            adapter.generate_config(
                [make_node("spine1", "sonic", "192.0.2.1", role=NodeRole.SPINE)],
                sonic_path,
            )
        sonic_config = yaml.safe_load(sonic_path.read_text())
        assert "subscriptions" in sonic_config
        assert sonic_config["subscriptions"]["counters_db"]["target"] == "COUNTERS_DB"
        assert "interface_counters" not in sonic_config["subscriptions"]

    def test_subscribe_kinds_have_no_target_on_target_entry(self, tmp_path):
        """Subscribe-mode kinds (ceos, srlinux) don't need a per-target
        target field; the prefix.target lives on the subscription block when
        present."""
        from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter

        adapter = GnmicAdapter()
        ceos_path = tmp_path / "ceos.yaml"
        adapter.generate_config([make_node("leaf1", "ceos", "172.20.20.4")], ceos_path)
        ceos_config = yaml.safe_load(ceos_path.read_text())
        assert "target" not in ceos_config["targets"]["172.20.20.4:6030"]
        assert "target" not in ceos_config["subscriptions"]["interface_counters"]

    def test_mixed_sonic_and_ceos_raises(self, tmp_path):
        """Mixed physical-SONiC + ceos topologies aren't supported — different
        config shapes. Caller should split the topology by kind."""
        from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter

        adapter = GnmicAdapter()
        config_path = tmp_path / "mixed.yaml"
        with pytest.raises(ValueError, match="Mixed kinds"):
            adapter.generate_config(
                [
                    make_node("spine1", "sonic", "192.0.2.1", role=NodeRole.SPINE),
                    make_node("leaf1", "ceos", "192.0.2.2", role=NodeRole.LEAF),
                ],
                config_path,
            )


class TestGenerateConfig:
    def test_polling_config_has_targets_only(self, get_only_devices, tmp_path):
        """A Get-only kind generates polling config (targets only, no subscriptions)."""
        from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter

        adapter = GnmicAdapter()
        config_path = tmp_path / "gnmic.yaml"
        adapter.generate_config(get_only_devices, config_path)

        config = yaml.safe_load(config_path.read_text())
        assert "172.20.20.4:8080" in config["targets"]
        assert "172.20.20.5:8080" in config["targets"]
        assert config["targets"]["172.20.20.4:8080"]["insecure"] is True
        assert "subscriptions" not in config
        assert "outputs" not in config

    def test_subscribe_config_has_subscriptions(self, subscribe_devices, tmp_path):
        """ceos generates subscribe config with subscriptions and prometheus output."""
        from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter

        adapter = GnmicAdapter()
        config_path = tmp_path / "gnmic.yaml"
        adapter.generate_config(subscribe_devices, config_path)

        config = yaml.safe_load(config_path.read_text())
        assert "172.20.20.4:6030" in config["targets"]
        sub = config["subscriptions"]["interface_counters"]
        assert "/openconfig-interfaces:interfaces/interface/state/counters" in sub["paths"]
        assert sub["mode"] == "stream"
        prom = config["outputs"]["prom"]
        assert prom["type"] == "prometheus"

    def test_uses_sidecar_credentials(self, get_only_devices, tmp_path):
        from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter

        adapter = GnmicAdapter()
        config_path = tmp_path / "gnmic.yaml"
        sidecar = {"ssh": {"user": "myuser", "password": "mypass"}}
        adapter.generate_config(get_only_devices, config_path, sidecar_credentials=sidecar)

        config = yaml.safe_load(config_path.read_text())
        target = config["targets"]["172.20.20.4:8080"]
        assert target["username"] == "myuser"
        assert target["password"] == "mypass"


class TestModeSelection:
    def test_a_get_only_kind_needs_polling(self, get_only_devices):
        from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter

        adapter = GnmicAdapter()
        assert adapter.needs_polling(get_only_devices) is True

    def test_ceos_uses_subscribe(self, subscribe_devices):
        from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter

        adapter = GnmicAdapter()
        assert adapter.needs_polling(subscribe_devices) is False


class TestContainerLifecycle:
    """start() claims the host's collector slot, then runs this installation's
    collector under its own name and labels (test_managed_collector.py has
    every ownership case)."""

    @patch("fabricgym._infrastructure.telemetry.gnmic._build_gnmi_exporter_image")
    def test_start_polling_runs_exporter_container(
        self, mock_build, get_only_devices, tmp_path, monkeypatch
    ):
        from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter
        from fabricgym._infrastructure.telemetry.managed_collector import ManagedCollector

        docker = FakeDocker.of([]).install(monkeypatch)
        config_path = tmp_path / "gnmic.yaml"
        config_path.write_text("targets: {}")
        collector = ManagedCollector(tmp_path)
        GnmicAdapter().start(config_path, get_only_devices, collector=collector)

        mock_build.assert_called_once()
        (started,) = docker.started
        assert started.name == collector.name
        assert started.mounts[str(config_path.resolve())] == "/app/gnmi_exporter.yaml"

    def test_start_subscribe_runs_labelled_gnmic_container(
        self, subscribe_devices, tmp_path, monkeypatch
    ):
        from fabricgym._config.installation.identity import current_identity
        from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter
        from fabricgym._infrastructure.telemetry.managed_collector import ManagedCollector

        docker = FakeDocker.of([]).install(monkeypatch)
        config_path = tmp_path / "gnmic.yaml"
        config_path.write_text("targets: {}")
        marker = tmp_path / ".in_progress.r1"
        GnmicAdapter().start(
            config_path,
            subscribe_devices,
            collector=ManagedCollector(tmp_path, run_marker=marker),
        )

        (started,) = docker.started
        me = current_identity()
        assert started.name == f"fabricgym-gnmic-{me.id8}"
        assert started.labels == me.labels(component="gnmi-collector", run=str(marker))
        assert "subscribe" in docker.calls[-1]

    def test_start_defaults_to_the_config_files_directory(
        self, subscribe_devices, tmp_path, monkeypatch
    ):
        from fabricgym._config.installation.identity import current_identity
        from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter
        from fabricgym._infrastructure.telemetry.managed_collector import LEGACY_NAME

        legacy = FakeContainer(
            name=LEGACY_NAME,
            labels={},
            mounts={str((tmp_path / "gnmic.yaml").resolve()): "/app/gnmic.yaml"},
        )
        docker = FakeDocker.of([legacy], removable={LEGACY_NAME}).install(monkeypatch)
        config_path = tmp_path / "gnmic.yaml"
        config_path.write_text("targets: {}")
        GnmicAdapter().start(config_path, subscribe_devices)

        assert docker.removed == [LEGACY_NAME]
        assert [c.name for c in docker.started] == [f"fabricgym-gnmic-{current_identity().id8}"]

    def test_start_refuses_a_foreign_collector_before_running_anything(
        self, subscribe_devices, tmp_path, monkeypatch
    ):
        from fabricgym._application.exceptions import TelemetryError
        from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter
        from fabricgym._infrastructure.telemetry.managed_collector import LEGACY_NAME

        attached = FakeContainer(name=LEGACY_NAME, labels={})
        docker = FakeDocker.of([attached]).install(monkeypatch)
        config_path = tmp_path / "gnmic.yaml"
        config_path.write_text("targets: {}")
        with pytest.raises(TelemetryError, match="not started by this installation"):
            GnmicAdapter().start(config_path, subscribe_devices)
        assert docker.started == []
        assert docker.removal_calls == []


def test_container_cert_paths_use_node_name():
    """Container-internal paths are scoped per node name, not host paths."""
    from fabricgym._infrastructure.telemetry.gnmic import _container_cert_paths

    paths = _container_cert_paths("myswitch")
    assert paths["cert"] == "/etc/fabricgym/gnmi-certs/myswitch/client.cer"
    assert paths["key"] == "/etc/fabricgym/gnmi-certs/myswitch/client.key"
    assert paths["ca"] == "/etc/fabricgym/gnmi-certs/myswitch/ca.cer"


class TestStartPollingMtlsGuard:
    """Task 9: polling adapter doesn't support TLS; mixing with mTLS must fail."""

    def test_start_rejects_polling_plus_mtls(self, monkeypatch):
        """Polling adapter doesn't support TLS; mixing with mTLS must fail loudly."""
        from fabricgym._domain.fabric.gnmi import GnmiConfig, GnmiTlsMode
        from fabricgym._infrastructure.telemetry.gnmic import (
            GnmicAdapter,
            GnmiConfigError,
        )

        node = DeployedNode(
            name="sw1",
            role=NodeRole.LEAF,
            tier=0,
            profile="p",
            kind="getonly-vs",  # uses polling adapter
            nos_version="latest",
            fabric_ip=None,
            control_address="192.0.2.10",
            interfaces=[],
            executor=ExecutorConfig(type="ssh"),
            gnmi=GnmiConfig(port=8080, tls_mode=GnmiTlsMode.MTLS_SKIP_VERIFY),
        )
        adapter = GnmicAdapter()
        # Refused before any docker call: no fake installed, and the unit
        # guard fails a real `docker rm`.
        with pytest.raises(GnmiConfigError, match="Polling adapter"):
            adapter.start(
                config_path=None,
                devices=[node],
                credential_store=None,
            )

    def test_start_accepts_polling_with_insecure(self, monkeypatch, tmp_path):
        """Polling with insecure gNMI works fine."""
        from fabricgym._domain.fabric.gnmi import GnmiConfig, GnmiTlsMode
        from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter

        node = DeployedNode(
            name="sw1",
            role=NodeRole.LEAF,
            tier=0,
            profile="p",
            kind="getonly-vs",
            nos_version="latest",
            fabric_ip=None,
            control_address="192.0.2.10",
            interfaces=[],
            executor=ExecutorConfig(type="ssh"),
            gnmi=GnmiConfig(port=8080, tls_mode=GnmiTlsMode.INSECURE),
        )
        adapter = GnmicAdapter()
        config_path = tmp_path / "test.yaml"
        config_path.write_text("targets: {}")
        # Mock subprocess to avoid actual docker calls
        FakeDocker.of([]).install(monkeypatch)
        monkeypatch.setattr(
            "fabricgym._infrastructure.telemetry.gnmic._build_gnmi_exporter_image", lambda: None
        )
        # Should not raise
        adapter.start(config_path=config_path, devices=[node], credential_store=None)

    def test_start_accepts_subscribe_with_mtls(self, monkeypatch, tmp_path):
        """Subscribe mode works with mTLS."""
        from fabricgym._domain.fabric.credentials import CredentialStore, GnmiMtlsCredential
        from fabricgym._domain.fabric.gnmi import GnmiConfig, GnmiTlsMode
        from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter

        node = DeployedNode(
            name="sw1",
            role=NodeRole.LEAF,
            tier=0,
            profile="p",
            kind="sonic",  # uses subscribe adapter
            nos_version="20241211",
            fabric_ip=None,
            control_address="192.0.2.10",
            interfaces=[],
            executor=ExecutorConfig(type="ssh"),
            gnmi=GnmiConfig(
                port=8080,
                tls_mode=GnmiTlsMode.MTLS_SKIP_VERIFY,
                credential_ref="lab",
            ),
        )
        store = CredentialStore(
            {
                "lab": GnmiMtlsCredential(
                    client_cert_path="/tmp/c.cer",
                    client_key_path="/tmp/c.key",
                )
            }
        )
        adapter = GnmicAdapter()
        config_path = tmp_path / "test.yaml"
        config_path.write_text("targets: {}")
        # Mock subprocess
        FakeDocker.of([]).install(monkeypatch)
        # Should not raise — subscribe adapter handles mTLS
        adapter.start(config_path=config_path, devices=[node], credential_store=store)


class TestExporterMetricRegistration:
    def test_pfc_priority_metrics_registered(self):
        from fabricgym._infrastructure.telemetry.exporter import GNMIC_METRICS

        assert "fabricgym_pfc_in_priority_pkts" in GNMIC_METRICS
        assert "fabricgym_pfc_out_priority_pkts" in GNMIC_METRICS

    def test_dead_subscribe_mode_names_dropped(self):
        """The interfaces_interface_state_counters_* names were never
        emitted under the broken pipeline. After followup #6 they have
        no live source; they must not appear in GNMIC_METRICS so the
        exporter doesn't run dead query_range calls per run."""
        from fabricgym._infrastructure.telemetry.exporter import GNMIC_METRICS

        for dead_name in (
            "interfaces_interface_state_counters_in_octets",
            "interfaces_interface_state_counters_out_octets",
            "interfaces_interface_state_counters_in_pkts",
            "interfaces_interface_state_counters_out_pkts",
            "interfaces_interface_state_counters_in_discards",
            "interfaces_interface_state_counters_out_discards",
            "interfaces_interface_state_counters_in_errors",
            "interfaces_interface_state_counters_out_errors",
        ):
            assert dead_name not in GNMIC_METRICS, (
                f"{dead_name} is dead under the OC iface rename pipeline"
            )


class TestStreamMode:
    """Subscriptions default to on-change (SONiC's case: tests/unit/sonic)."""

    def test_openconfig_subscriptions_follow_the_setting(self, subscribe_devices):
        from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter

        with patch("fabricgym._config.settings.get_settings") as settings:
            settings.return_value.telemetry.gnmi_stream_mode = "on-change"
            cfg = GnmicAdapter()._build_subscribe_config_generic(subscribe_devices, None)
        subs = cfg["subscriptions"]
        assert subs, "the builder emitted no subscriptions; the check would pass vacuously"
        for name, sub in subs.items():
            assert sub["stream-mode"] == "on-change", name
            assert "sample-interval" not in sub, name


def test_the_prometheus_output_never_expires_a_quiet_metric(subscribe_devices):
    """An on-change stream sends nothing for a counter that does not change;
    with gnmic's default 60 s expiration a queue's zero drop count would vanish
    from /metrics after a minute. (SONiC's builder: tests/unit/sonic.)"""
    from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter

    adapter = GnmicAdapter()
    generic = adapter._build_subscribe_config_generic(subscribe_devices, None)
    (output,) = generic["outputs"].values()
    assert output["expiration"] == "-1s"
