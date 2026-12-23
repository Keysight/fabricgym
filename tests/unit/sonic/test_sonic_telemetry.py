"""SONiC's gNMI builder (``fabricgym.sonic.telemetry``): the COUNTERS_DB
subscription, port and queue OID resolution, and the SAI renames onto core's
``fabricgym_*`` vocabulary.

The builder cases moved here from core's gnmic tests with their expectations
unchanged; the builder runs with core's real ``GnmiBuildContext``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml

import fabricgym._infrastructure.telemetry.gnmic as core_gnmic
from fabricgym._domain.fabric.credentials import CredentialStore, GnmiMtlsCredential
from fabricgym._domain.fabric.deployed import DeployedNode, ExecutorConfig
from fabricgym._domain.fabric.gnmi import GnmiConfig, GnmiTlsMode
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym.sonic import NOS_DEFINITION
from fabricgym.sonic import telemetry as sonic_telemetry
from fabricgym.telemetry import METRIC_NAMES, GnmiBuildContext
from tests.unit.infrastructure.telemetry.helpers import make_node

pytestmark = pytest.mark.unit


def _ctx(credential_store: CredentialStore | None = None) -> GnmiBuildContext:
    """Core's context, as its collector builds it for a config."""
    return core_gnmic.GnmicAdapter()._build_context(None, credential_store)


def _build(
    devices: list[DeployedNode],
    credential_store: CredentialStore | None = None,
    port_oids: dict[str, str] | None = None,
) -> dict[str, Any]:
    """SONiC's builder, with port OID resolution stubbed when ``port_oids``
    is given (otherwise the test patches it itself)."""
    ctx = _ctx(credential_store)
    if port_oids is None:
        return sonic_telemetry.build_subscribe_config(devices, ctx)
    with patch.object(sonic_telemetry, "_resolve_port_oids", return_value=port_oids):
        return sonic_telemetry.build_subscribe_config(devices, ctx)


@pytest.fixture
def stub_queue_oids():
    """Default-stub the queue OID resolver — most tests don't exercise it.
    Tests that want queue OID behavior should override via their own patch."""
    with patch.object(sonic_telemetry, "_resolve_queue_oids", return_value={}):
        yield


def test_every_rename_targets_core_vocabulary() -> None:
    targets = {new_name for new_name, _ in sonic_telemetry._SAI_TO_OPENCONFIG_RENAMES.values()}
    assert targets <= set(METRIC_NAMES)


def test_core_gnmic_names_no_sonic_counter_tables() -> None:
    source = Path(core_gnmic.__file__).read_text()
    assert "COUNTERS_DB" not in source
    assert "SAI_" not in source


def test_the_profile_carries_its_own_builder() -> None:
    profile = NOS_DEFINITION.telemetry
    assert profile is sonic_telemetry.GNMI_PROFILE
    assert profile.build is sonic_telemetry.build_subscribe_config


@pytest.mark.usefixtures("stub_queue_oids")
def test_the_prometheus_output_never_expires_a_quiet_metric():
    """An on-change stream sends nothing for a counter that does not change;
    with gnmic's default 60 s expiration a queue's zero drop count would vanish
    from /metrics after a minute."""
    sonic = _build([make_node("leaf1", "sonic", "10.0.0.1")], port_oids={"Ethernet0": "oid:0x1"})
    (output,) = sonic["outputs"].values()
    assert output["expiration"] == "-1s"


class TestResolvePortOids:
    @patch("fabricgym.sonic.telemetry.subprocess.run")
    def test_returns_port_to_oid_map(self, mock_run):
        mock_run.return_value.returncode = 0
        mock_run.return_value.stdout = """[
          {
            "source": "192.0.2.1:8080",
            "target": "COUNTERS_DB",
            "updates": [
              {
                "Path": "COUNTERS_PORT_NAME_MAP",
                "values": {
                  "COUNTERS_PORT_NAME_MAP": {
                    "Ethernet0": "oid:0x100000000004f",
                    "Ethernet4": "oid:0x1000000000067"
                  }
                }
              }
            ]
          }
        ]"""

        device = make_node("leaf1", "sonic", "192.0.2.1", role=NodeRole.LEAF)
        result = sonic_telemetry._resolve_port_oids(device, ("admin", "admin"), _ctx())

        assert result == {
            "Ethernet0": "oid:0x100000000004f",
            "Ethernet4": "oid:0x1000000000067",
        }

    @patch("fabricgym.sonic.telemetry.subprocess.run")
    def test_raises_on_subprocess_failure(self, mock_run):
        from fabricgym.sonic.telemetry import SonicOidResolutionError

        mock_run.return_value.returncode = 1
        mock_run.return_value.stderr = "connection refused"

        device = make_node("leaf1", "sonic", "192.0.2.1", role=NodeRole.LEAF)
        with pytest.raises(SonicOidResolutionError) as exc:
            sonic_telemetry._resolve_port_oids(device, ("admin", "admin"), _ctx())
        assert "leaf1" in str(exc.value)
        assert "192.0.2.1" in str(exc.value)

    @patch("fabricgym.sonic.telemetry.subprocess.run")
    def test_raises_on_empty_response(self, mock_run):
        """A successful Get with no updates is also a failure to resolve."""
        from fabricgym.sonic.telemetry import SonicOidResolutionError

        mock_run.return_value.returncode = 0
        mock_run.return_value.stdout = "[]"

        device = make_node("leaf1", "sonic", "192.0.2.1", role=NodeRole.LEAF)
        with pytest.raises(SonicOidResolutionError):
            sonic_telemetry._resolve_port_oids(device, ("admin", "admin"), _ctx())


class TestSaiRenameMapping:
    def test_pfc_rx_mapping_present(self):
        from fabricgym.sonic.telemetry import _SAI_TO_OPENCONFIG_RENAMES

        # Mapping is keyed by a regex matching SAI counter names; each value is
        # (new_metric_name, {label_name: regex_capture_group_index}).
        # Find the entry that handles SAI_PORT_STAT_PFC_<N>_RX_PKTS.
        matched = [
            (pattern, target)
            for pattern, target in _SAI_TO_OPENCONFIG_RENAMES.items()
            if "PFC" in pattern and "RX" in pattern
        ]
        assert len(matched) == 1
        pattern, (new_name, labels) = matched[0]
        assert new_name == "fabricgym_pfc_in_priority_pkts"
        assert "priority" in labels

    def test_pfc_tx_mapping_present(self):
        from fabricgym.sonic.telemetry import _SAI_TO_OPENCONFIG_RENAMES

        matched = [
            (pattern, target)
            for pattern, target in _SAI_TO_OPENCONFIG_RENAMES.items()
            if "PFC" in pattern and "TX" in pattern
        ]
        assert len(matched) == 1
        _, (new_name, labels) = matched[0]
        assert new_name == "fabricgym_pfc_out_priority_pkts"
        assert "priority" in labels

    def test_mapping_keys_are_valid_regexes(self):
        import re

        from fabricgym.sonic.telemetry import _SAI_TO_OPENCONFIG_RENAMES

        for pattern in _SAI_TO_OPENCONFIG_RENAMES:
            re.compile(pattern)  # must not raise


class TestSaiPortIfaceRenameMapping:
    """SAI per-port interface counter rename mapping must cover the
    canonical fabricgym_iface_* names that replaced the OC-YANG-sourced
    counters."""

    def test_octets_pair_present(self):
        from fabricgym.sonic.telemetry import _SAI_TO_OPENCONFIG_RENAMES

        targets = {new_name for new_name, _ in _SAI_TO_OPENCONFIG_RENAMES.values()}
        assert "fabricgym_iface_in_octets" in targets
        assert "fabricgym_iface_out_octets" in targets

    def test_mac_pause_pair_present(self):
        """SAI_PORT_STAT_PAUSE_RX/TX_PKTS supplant the OC-YANG
        ethernet/state/counters/in/out-mac-pause-frames leaves."""
        from fabricgym.sonic.telemetry import _SAI_TO_OPENCONFIG_RENAMES

        targets = {new_name for new_name, _ in _SAI_TO_OPENCONFIG_RENAMES.values()}
        assert "fabricgym_iface_in_mac_pause_frames" in targets
        assert "fabricgym_iface_out_mac_pause_frames" in targets


@pytest.mark.usefixtures("stub_queue_oids")
class TestBuildSubscribeConfigSonic:
    @patch.object(sonic_telemetry, "_resolve_port_oids")
    def test_produces_counters_db_subscription(self, mock_resolve):
        mock_resolve.return_value = {"Ethernet0": "oid:0x100000000004f"}

        device = make_node("leaf1", "sonic", "192.0.2.1", role=NodeRole.LEAF)
        config = _build([device])

        subs = config["subscriptions"]
        assert "counters_db" in subs
        assert subs["counters_db"]["target"] == "COUNTERS_DB"
        assert "COUNTERS/oid:0x100000000004f" in subs["counters_db"]["paths"]
        # Old OC-YANG interface_counters subscription is retired —
        # everything moved to COUNTERS_DB at the 1s floor.
        assert "interface_counters" not in subs

    @patch.object(sonic_telemetry, "_resolve_port_oids")
    def test_no_openconfig_qos_paths(self, mock_resolve):
        """Regression guard: SONiC subscribe config must not include any
        openconfig-qos paths — they crash the gNMI server."""
        mock_resolve.return_value = {"Ethernet0": "oid:0x100000000004f"}

        device = make_node("leaf1", "sonic", "192.0.2.1", role=NodeRole.LEAF)
        config = _build([device])

        config_str = yaml.dump(config)
        assert "openconfig-qos" not in config_str

    @patch.object(sonic_telemetry, "_resolve_port_oids")
    def test_includes_event_processors_block(self, mock_resolve):
        """Config should reference event-processors that rename SAI counters."""
        mock_resolve.return_value = {"Ethernet0": "oid:0x100000000004f"}

        device = make_node("leaf1", "sonic", "192.0.2.1", role=NodeRole.LEAF)
        config = _build([device])

        assert "processors" in config
        # Each rename-mapping entry produces at least one processor.
        from fabricgym.sonic.telemetry import _SAI_TO_OPENCONFIG_RENAMES

        processor_yaml = yaml.dump(config["processors"])
        for new_name, _labels in _SAI_TO_OPENCONFIG_RENAMES.values():
            assert new_name in processor_yaml

        # Prometheus output must reference the processors.
        prom = config["outputs"]["prom"]
        assert "event-processors" in prom

    @patch.object(sonic_telemetry, "_resolve_port_oids")
    def test_resolves_oids_for_each_device(self, mock_resolve):
        """One OID-resolve call per SONiC device; paths list combined."""
        mock_resolve.side_effect = [
            {"Ethernet0": "oid:0x100000000004f"},
            {"Ethernet0": "oid:0x2000000000099"},
        ]

        devices = [
            make_node("leaf1", "sonic", "192.0.2.1", role=NodeRole.LEAF),
            make_node("leaf2", "sonic", "192.0.2.2", role=NodeRole.LEAF),
        ]
        config = _build(devices)

        assert mock_resolve.call_count == 2
        paths = config["subscriptions"]["counters_db"]["paths"]
        assert "COUNTERS/oid:0x100000000004f" in paths
        assert "COUNTERS/oid:0x2000000000099" in paths

    @patch.object(sonic_telemetry, "_resolve_port_oids")
    def test_dedups_overlapping_oids_across_devices(self, mock_resolve):
        """SAI OIDs are typically the same string across SONiC switches in a
        homogeneous fleet (same port→OID assignment, just different physical
        port mappings). gnmic broadcasts the counters_db subscription to every
        target, so without dedup we send the same path N times per OID — on
        a 4-switch fabric that's 128 paths instead of 32. Bisect tied the
        overlong path list to silent streams (followup item #2)."""
        mock_resolve.side_effect = [
            {"Ethernet0": "oid:0x100000000004f", "Ethernet4": "oid:0x100000000005f"},
            {"Ethernet0": "oid:0x100000000004f", "Ethernet4": "oid:0x100000000005f"},
        ]

        devices = [
            make_node("leaf1", "sonic", "192.0.2.1", role=NodeRole.LEAF),
            make_node("leaf2", "sonic", "192.0.2.2", role=NodeRole.LEAF),
        ]
        config = _build(devices)

        paths = config["subscriptions"]["counters_db"]["paths"]
        assert len(paths) == len(set(paths)), f"paths contains duplicates: {paths}"
        assert paths.count("COUNTERS/oid:0x100000000004f") == 1
        assert paths.count("COUNTERS/oid:0x100000000005f") == 1

    @patch.object(sonic_telemetry, "_resolve_port_oids")
    def test_emits_per_switch_per_port_interface_tag_processors(self, mock_resolve):
        """Each (device, OID) pair gets its own event-add-tag processor that
        injects `interface=<port_name>`, conditioned on source=<device.name>
        so OID spaces that differ across switches don't cross-pollinate
        the interface label. The recording rule groups by
        (source, interface), so without these processors the rollup
        collapses fleet-wide."""
        mock_resolve.side_effect = [
            {"Ethernet0": "oid:0xaaa", "Ethernet4": "oid:0xbbb"},
            {"Ethernet0": "oid:0xccc"},
        ]

        devices = [
            make_node("leaf1", "sonic", "192.0.2.1", role=NodeRole.LEAF),
            make_node("leaf2", "sonic", "192.0.2.2", role=NodeRole.LEAF),
        ]
        config = _build(devices)

        add_iface = {
            name: spec
            for name, spec in config["processors"].items()
            if name.startswith("add-iface-")
        }
        assert set(add_iface) == {
            "add-iface-leaf1-ethernet0",
            "add-iface-leaf1-ethernet4",
            "add-iface-leaf2-ethernet0",
        }

        leaf1_eth0 = add_iface["add-iface-leaf1-ethernet0"]["event-add-tag"]
        assert leaf1_eth0["add"] == {"interface": "Ethernet0"}
        # Condition couples (source, oid) so exactly one processor matches per
        # event regardless of gnmic's event batching. value-names is dropped.
        # The oid value compared here must be the bare hex form (no "oid:"
        # prefix) because event-extract-tags's named-group captures the bare
        # hex.
        assert leaf1_eth0["condition"] == ('(.tags.source == "leaf1") and (.tags.oid == "0xaaa")')
        assert "value-names" not in leaf1_eth0

        # Pipeline order: extract → add-iface → rename. Add-iface MUST run
        # before rename, since rename rewrites the value-key away from the
        # OID-bearing path form.
        names = config["outputs"]["prom"]["event-processors"]
        last_extract = max(i for i, n in enumerate(names) if n.startswith("sai-extract-"))
        first_add = min(i for i, n in enumerate(names) if n.startswith("add-iface-"))
        first_rename = min(i for i, n in enumerate(names) if n.startswith("sai-rename-"))
        assert last_extract < first_add < first_rename

    @patch.object(sonic_telemetry, "_resolve_port_oids")
    def test_processor_regex_matches_gnmic_path_form(self, mock_resolve):
        """Regression guard. gnmic feeds processors the path-form value-key
        (`/COUNTERS/oid:0x.../SAI_PORT_STAT_PFC_<N>_<DIR>_PKTS`), not the
        underscore-flattened form. The wrapped regex in the rename
        processor must match that path form, otherwise live PFC counters
        never get renamed (raw SAI metric names leak through to Prometheus
        instead of fabricgym_pfc_*)."""
        import re

        mock_resolve.return_value = {"Ethernet0": "oid:0x100000000004f"}

        device = make_node("leaf1", "sonic", "192.0.2.1", role=NodeRole.LEAF)
        config = _build([device])

        rx_processor = config["processors"]["sai-rename-0"]["event-strings"]
        rx_pattern = rx_processor["transforms"][0]["replace"]["old"]
        live_key = "/COUNTERS/oid:0x100000000004f/SAI_PORT_STAT_PFC_3_RX_PKTS"
        match = re.match(rx_pattern, live_key)
        assert match is not None, f"pattern {rx_pattern!r} did not match {live_key!r}"
        assert match.group("priority") == "3"
        assert match.group("oid") == "0x100000000004f"

    @patch.object(sonic_telemetry, "_resolve_port_oids")
    def test_emits_one_target_per_switch(self, mock_resolve):
        """With the OC-YANG subscription retired and only one COUNTERS_DB
        subscription remaining, there's no need for the dual synthetic
        target split (which existed to force one Subscribe per gRPC
        connection on SONiC 202012). Each switch produces a single
        canonically-named target. The strip-source-suffix processor is
        likewise gone — no suffix to strip."""
        mock_resolve.return_value = {"Ethernet0": "oid:0xabc"}

        devices = [
            make_node("leaf1", "sonic", "192.0.2.1", role=NodeRole.LEAF),
            make_node("leaf2", "sonic", "192.0.2.2", role=NodeRole.LEAF),
        ]
        config = _build(devices)

        targets = config["targets"]
        assert set(targets) == {"leaf1", "leaf2"}
        assert targets["leaf1"]["address"] == "192.0.2.1:8080"
        assert targets["leaf1"]["subscriptions"] == ["counters_db"]
        assert targets["leaf2"]["subscriptions"] == ["counters_db"]
        assert targets["leaf1"]["username"] == "admin"

        assert set(config["subscriptions"]) == {"counters_db"}
        assert "strip-source-suffix" not in config["processors"]


class TestBuildSubscribeConfigSonicQueues:
    """Queue OIDs are subscribed via the same COUNTERS_DB subscription as
    port OIDs (one shared path list). Each queue OID gets an add-queue-*
    processor that injects both `interface` and `queue` tags."""

    @patch.object(sonic_telemetry, "_resolve_port_oids")
    @patch.object(sonic_telemetry, "_resolve_queue_oids")
    def test_queue_paths_join_counters_db(self, mock_q, mock_p):
        mock_p.return_value = {"Ethernet0": "oid:0xport0"}
        mock_q.return_value = {
            "oid:0xq0": ("Ethernet0", "0"),
            "oid:0xq5": ("Ethernet0", "5"),
        }

        device = make_node("leaf1", "sonic", "192.0.2.1", role=NodeRole.LEAF)
        config = _build([device])

        paths = config["subscriptions"]["counters_db"]["paths"]
        assert "COUNTERS/oid:0xq0" in paths
        assert "COUNTERS/oid:0xq5" in paths
        assert "COUNTERS/oid:0xport0" in paths

    @patch.object(sonic_telemetry, "_resolve_port_oids")
    @patch.object(sonic_telemetry, "_resolve_queue_oids")
    def test_add_queue_processors_inject_interface_and_queue_tags(self, mock_q, mock_p):
        mock_p.return_value = {"Ethernet0": "oid:0xport0"}
        mock_q.return_value = {"oid:0xq5": ("Ethernet0", "5")}

        device = make_node("leaf1", "sonic", "192.0.2.1", role=NodeRole.LEAF)
        config = _build([device])

        proc_name = "add-queue-leaf1-ethernet0-5"
        assert proc_name in config["processors"]
        add_tag = config["processors"][proc_name]["event-add-tag"]
        assert add_tag["condition"] == ('(.tags.source == "leaf1") and (.tags.oid == "0xq5")')
        assert add_tag["add"] == {"interface": "Ethernet0", "queue": "5"}

        names = config["outputs"]["prom"]["event-processors"]
        assert proc_name in names
        last_extract = max(i for i, n in enumerate(names) if n.startswith("sai-extract-"))
        first_rename = min(i for i, n in enumerate(names) if n.startswith("sai-rename-"))
        assert last_extract < names.index(proc_name) < first_rename


class TestSaiQueueRenameMapping:
    """The nine queue counters Section 4.3 and the queue diagnostics read
    (three buffer-occupancy counters, queue traffic, drops, ECN marks) each
    have a rename entry so they reach parquet. The three buffer counters stay
    separate metrics: which ones a switch exposes varies by platform, and the
    report picks what to show."""

    def test_all_nine_queue_renames_present(self):
        from fabricgym.sonic.telemetry import _SAI_TO_OPENCONFIG_RENAMES

        expected = {
            "fabricgym_queue_shared_watermark_bytes",
            "fabricgym_queue_watermark_bytes",
            "fabricgym_queue_current_occupancy_bytes",
            "fabricgym_queue_out_bytes",
            "fabricgym_queue_out_pkts",
            "fabricgym_queue_dropped_bytes",
            "fabricgym_queue_dropped_pkts",
            "fabricgym_queue_ecn_marked_bytes",
            "fabricgym_queue_ecn_marked_pkts",
        }
        actual_targets = {new_name for new_name, _ in _SAI_TO_OPENCONFIG_RENAMES.values()}
        assert expected.issubset(actual_targets)

    @pytest.mark.parametrize(
        ("sai_name", "metric"),
        [
            ("SAI_QUEUE_STAT_SHARED_WATERMARK_BYTES", "fabricgym_queue_shared_watermark_bytes"),
            ("SAI_QUEUE_STAT_WATERMARK_BYTES", "fabricgym_queue_watermark_bytes"),
            ("SAI_QUEUE_STAT_CURR_OCCUPANCY_BYTES", "fabricgym_queue_current_occupancy_bytes"),
        ],
    )
    def test_each_buffer_counter_maps_to_exactly_its_own_metric(self, sai_name, metric):
        import re

        from fabricgym.sonic.telemetry import _SAI_TO_OPENCONFIG_RENAMES

        targets = [
            new_name
            for pattern, (new_name, _) in _SAI_TO_OPENCONFIG_RENAMES.items()
            if re.match(pattern, sai_name)
        ]
        assert targets == [metric]


@pytest.mark.usefixtures("stub_queue_oids")
class TestSubscribeTlsBlock:
    """Per-target TLS config emitted for non-insecure SONiC nodes.

    gnmic 0.45 silently ignores the nested ``tls: {cert-file, ...}`` shape
    and only honors flat target-level keys (``tls-cert``, ``tls-key``,
    ``tls-ca``, ``skip-verify``). The earlier nested-block form left
    skip-verify=true unread, so every SONiC target with a self-signed cert
    failed the handshake with 'x509: certificate signed by unknown
    authority'."""

    def _make_sonic_node(
        self,
        name: str = "sw1",
        control_address: str = "192.0.2.10",
        gnmi_kwargs: dict | None = None,
    ) -> DeployedNode:
        from fabricgym._domain.fabric.deployed import DeployedInterface

        gnmi = None
        if gnmi_kwargs is not None:
            from fabricgym._domain.fabric.gnmi import GnmiConfig

            gnmi = GnmiConfig(**gnmi_kwargs)
        return DeployedNode(
            name=name,
            role=NodeRole.LEAF,
            tier=0,
            profile="p",
            kind="sonic",
            nos_version="20241211",
            fabric_ip=None,
            control_address=control_address,
            interfaces=[
                DeployedInterface(
                    name="Ethernet0", ip=None, prefix_len=None, peer="h1", peer_port="p1"
                )
            ],
            executor=ExecutorConfig.model_validate({"type": "ssh"}),
            gnmi=gnmi,
        )

    def test_emits_tls_block_for_mtls_skip_verify_node(self):
        """Per-target tls: block uses container-internal paths; insecure is absent."""
        from fabricgym._domain.fabric.credentials import CredentialStore, GnmiMtlsCredential
        from fabricgym._domain.fabric.gnmi import GnmiTlsMode

        node = self._make_sonic_node(
            gnmi_kwargs={
                "port": 50051,
                "tls_mode": GnmiTlsMode.MTLS_SKIP_VERIFY,
                "credential_ref": "lab",
            }
        )
        store = CredentialStore(
            {
                "lab": GnmiMtlsCredential(
                    client_cert_path="/host/c.cer",
                    client_key_path="/host/c.key",
                )
            }
        )

        cfg = _build([node], credential_store=store, port_oids={"Ethernet0": "oid:0x1"})
        target = cfg["targets"]["sw1"]
        assert target["address"] == "192.0.2.10:50051"
        assert target["tls-cert"] == "/etc/fabricgym/gnmi-certs/sw1/client.cer"
        assert target["tls-key"] == "/etc/fabricgym/gnmi-certs/sw1/client.key"
        assert target["skip-verify"] is True
        # Nested form is silently ignored by gnmic 0.45.
        assert "tls" not in target, "nested tls block must not be emitted"
        # Mutually exclusive with insecure
        assert "insecure" not in target, "insecure must not be set alongside tls"

    def test_emits_tls_block_for_mtls_verify_node(self):
        """MTLS_VERIFY emits cert, key, and ca; no skip-verify."""
        from fabricgym._domain.fabric.credentials import CredentialStore, GnmiMtlsCredential
        from fabricgym._domain.fabric.gnmi import GnmiTlsMode

        node = self._make_sonic_node(
            gnmi_kwargs={
                "port": 50051,
                "tls_mode": GnmiTlsMode.MTLS_VERIFY,
                "credential_ref": "lab",
            }
        )
        store = CredentialStore(
            {
                "lab": GnmiMtlsCredential(
                    client_cert_path="/host/c.cer",
                    client_key_path="/host/c.key",
                    ca_cert_path="/host/ca.cer",
                )
            }
        )

        cfg = _build([node], credential_store=store, port_oids={"Ethernet0": "oid:0x1"})
        target = cfg["targets"]["sw1"]
        assert target["tls-cert"] == "/etc/fabricgym/gnmi-certs/sw1/client.cer"
        assert target["tls-key"] == "/etc/fabricgym/gnmi-certs/sw1/client.key"
        assert target["tls-ca"] == "/etc/fabricgym/gnmi-certs/sw1/ca.cer"
        assert "skip-verify" not in target
        assert "tls" not in target
        assert "insecure" not in target

    def test_emits_tls_block_for_skip_verify_node(self):
        """SKIP_VERIFY emits only skip-verify: true; no cert paths."""
        from fabricgym._domain.fabric.gnmi import GnmiTlsMode

        node = self._make_sonic_node(
            gnmi_kwargs={"port": 50051, "tls_mode": GnmiTlsMode.SKIP_VERIFY}
        )

        cfg = _build([node], credential_store=None, port_oids={"Ethernet0": "oid:0x1"})
        target = cfg["targets"]["sw1"]
        assert target["skip-verify"] is True
        assert "tls" not in target
        assert "tls-cert" not in target
        assert "tls-key" not in target
        assert "insecure" not in target

    def test_omits_tls_block_for_insecure_node(self):
        """gnmi=None falls back to (8080, insecure); no tls block emitted."""
        node = self._make_sonic_node()  # gnmi=None

        cfg = _build([node], credential_store=None, port_oids={"Ethernet0": "oid:0x1"})
        target = cfg["targets"]["sw1"]
        assert target["address"] == "192.0.2.10:8080"
        assert "tls" not in target
        assert target["insecure"] is True

    def test_omits_tls_block_for_explicit_insecure_gnmi(self):
        """Explicit tls_mode=insecure also produces no tls block."""
        from fabricgym._domain.fabric.gnmi import GnmiTlsMode

        node = self._make_sonic_node(gnmi_kwargs={"port": 8080, "tls_mode": GnmiTlsMode.INSECURE})

        cfg = _build([node], credential_store=None, port_oids={"Ethernet0": "oid:0x1"})
        target = cfg["targets"]["sw1"]
        assert "tls" not in target
        assert target["insecure"] is True

    def test_address_uses_gnmi_port_override(self):
        """When gnmi.port is set, the resolver uses it (not the kind default)."""
        from fabricgym._domain.fabric.gnmi import GnmiTlsMode

        node = self._make_sonic_node(gnmi_kwargs={"port": 9339, "tls_mode": GnmiTlsMode.INSECURE})

        cfg = _build([node], credential_store=None, port_oids={"Ethernet0": "oid:0x1"})
        assert cfg["targets"]["sw1"]["address"] == "192.0.2.10:9339"

    def test_sonic_counters_db_sample_interval_meets_server_minimum(self):
        """SONiC's gNMI COUNTERS_DB target enforces a 1s floor:

            `invalid interval: Xms. It cannot be less than 1s`

        Subscribing below it returns InvalidArgument and produces zero
        data, so the emitted config must stay ≥ 1s on this target."""
        from fabricgym._domain.fabric.gnmi import GnmiTlsMode

        node = self._make_sonic_node(
            gnmi_kwargs={"port": 50051, "tls_mode": GnmiTlsMode.SKIP_VERIFY}
        )

        with patch("fabricgym._config.settings.get_settings") as settings:
            settings.return_value.telemetry.gnmi_stream_mode = "sample"
            cfg = _build([node], port_oids={"Ethernet0": "oid:0x1"})

        sub = cfg["subscriptions"]["counters_db"]
        assert sub["stream-mode"] == "sample"
        assert sub["sample-interval"].endswith("s"), sub["sample-interval"]
        seconds = int(sub["sample-interval"].rstrip("s"))
        assert seconds >= 1, f"counters_db sample-interval={seconds}s below SONiC server minimum 1s"


class TestExporterMetricRegistration:
    def test_iface_metrics_registered(self):
        """Every fabricgym_iface_* SAI rename target must be registered
        in GNMIC_METRICS so timeseries Parquet export captures them."""
        from fabricgym._infrastructure.telemetry.exporter import GNMIC_METRICS
        from fabricgym.sonic.telemetry import _SAI_TO_OPENCONFIG_RENAMES

        for new_name, _labels in _SAI_TO_OPENCONFIG_RENAMES.values():
            if new_name.startswith("fabricgym_iface_"):
                assert new_name in GNMIC_METRICS, f"{new_name} renamed but not exported"

    def test_rename_targets_are_in_exporter_list(self):
        """Every metric name we rename to must be exported."""
        from fabricgym._infrastructure.telemetry.exporter import GNMIC_METRICS
        from fabricgym.sonic.telemetry import _SAI_TO_OPENCONFIG_RENAMES

        for new_name, _labels in _SAI_TO_OPENCONFIG_RENAMES.values():
            assert new_name in GNMIC_METRICS, f"{new_name} renamed but not exported"


@pytest.mark.usefixtures("stub_queue_oids")
class TestStreamMode:
    """Subscriptions default to on-change: a SONiC build's COUNTERS_DB sample
    stream repeated stale queue values while the database changed every 200 ms,
    and its on-change stream matched the database exactly."""

    def _sonic_config(self, mode: str | None):
        node = make_node("leaf1", "sonic", "10.0.0.1")
        with patch("fabricgym._config.settings.get_settings") as settings:
            settings.return_value.telemetry.gnmi_stream_mode = mode or "on-change"
            return _build([node], port_oids={"Ethernet0": "oid:0x1"})

    def test_counters_db_defaults_to_on_change_with_no_interval(self):
        sub = self._sonic_config(None)["subscriptions"]["counters_db"]
        assert sub["mode"] == "stream" and sub["stream-mode"] == "on-change"
        assert "sample-interval" not in sub

    def test_sample_mode_keeps_its_interval(self):
        sub = self._sonic_config("sample")["subscriptions"]["counters_db"]
        assert sub["stream-mode"] == "sample" and sub["sample-interval"] == "1s"


# The resolver cases below moved from core's test_gnmic_resolver.py with its
# node and store helpers.
def _node(kind: str = "sonic", gnmi: GnmiConfig | None = None) -> DeployedNode:
    return DeployedNode(
        name="sw1",
        role=NodeRole.LEAF,
        tier=0,
        profile="p",
        kind=kind,
        nos_version="20241211",
        fabric_ip=None,
        control_address="192.0.2.10",
        interfaces=[],
        executor=ExecutorConfig(type="ssh"),
        gnmi=gnmi,
    )


def _store(**creds) -> CredentialStore:
    return CredentialStore(creds)


def test_resolve_queue_oids_filters_to_topology_ports(monkeypatch):
    """`_resolve_queue_oids` returns only OIDs for ports declared in
    `device.interfaces`. Chassis can carry 3000+ queue OIDs across ~250 ports;
    we restrict to the topology-deployed subset to avoid COUNTERS_DB starvation
    seen in lab probes."""
    from fabricgym._domain.fabric.deployed import DeployedInterface

    class FakeResult:
        returncode = 0
        stdout = (
            '[{"updates":[{"values":{"COUNTERS_QUEUE_NAME_MAP":'
            '{"Ethernet0:0":"oid:0xq00",'
            '"Ethernet0:5":"oid:0xq05",'
            '"Ethernet8:0":"oid:0xq80"}}}]}]'
        )
        stderr = ""

    monkeypatch.setattr(sonic_telemetry.subprocess, "run", lambda *a, **k: FakeResult())

    n = _node(gnmi=GnmiConfig(port=50051, tls_mode=GnmiTlsMode.INSECURE))
    n = n.model_copy(
        update={
            "interfaces": [
                DeployedInterface(
                    name="Ethernet0", ip=None, prefix_len=None, peer="x", peer_port="y"
                )
            ]
        }
    )
    result = sonic_telemetry._resolve_queue_oids(n, credentials=("u", "p"), ctx=_ctx())
    assert result == {
        "oid:0xq00": ("Ethernet0", "0"),
        "oid:0xq05": ("Ethernet0", "5"),
    }


def test_resolver_get_cmd_uses_resolved_flags(monkeypatch):
    """`_resolve_port_oids` builds the gnmic argv from the resolver output.

    We don't run subprocess here — assert on the argv via a recorded call.
    """
    recorded: dict[str, list[str]] = {}

    class FakeResult:
        returncode = 0
        stdout = '[{"updates":[{"values":{"COUNTERS_PORT_NAME_MAP":{"Ethernet0":"oid:0x1"}}}]}]'
        stderr = ""

    def fake_run(cmd, capture_output, text, timeout):  # noqa: D401
        recorded["cmd"] = cmd
        return FakeResult()

    monkeypatch.setattr(sonic_telemetry.subprocess, "run", fake_run)

    store = _store(
        lab=GnmiMtlsCredential(
            client_cert_path="/etc/lab/c.cer",
            client_key_path="/etc/lab/c.key",
        )
    )
    n = _node(
        gnmi=GnmiConfig(
            port=50051,
            tls_mode=GnmiTlsMode.MTLS_SKIP_VERIFY,
            credential_ref="lab",
        )
    )
    oids = sonic_telemetry._resolve_port_oids(n, credentials=("u", "p"), ctx=_ctx(store))
    assert oids == {"Ethernet0": "oid:0x1"}
    # The cmd argv must contain the mTLS flags and the right host:port
    assert "--tls-cert" in recorded["cmd"]
    assert "/etc/lab/c.cer" in recorded["cmd"]
    assert "--skip-verify" in recorded["cmd"]
    assert "--insecure" not in recorded["cmd"]
    assert "-a" in recorded["cmd"]
    assert "192.0.2.10:50051" in recorded["cmd"]
