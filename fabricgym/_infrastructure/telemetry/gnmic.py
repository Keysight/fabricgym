"""
gnmic gNMI adapter — collect switch counters over gNMI.

Each kind's gNMI telemetry profile (``GnmiProfile``, from its NOS definition or
``CORE_PROFILES``) gives its port, credentials and config builder. Two modes:
- Subscribe mode: gnmic's native subscribe + prometheus output. A profile
  with its own builder (SONiC's, in ``fabricgym.sonic.telemetry``) writes the
  config itself; the others ("ceos", "nokia_srlinux") use core's generic
  OpenConfig builder.
- Polling mode: for a kind that answers gNMI Get only. A custom gnmi_exporter
  calls `gnmic get` periodically. No shipped kind needs it today.

docker-sonic-vs (containerlab kind "sonic") runs no gNMI server at all.
"""

import re
import shutil
import subprocess
import time
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Final, Optional

import structlog
import yaml

from fabricgym._domain.fabric.credentials import CredentialStore, GnmiMtlsCredential
from fabricgym._domain.fabric.deployed import DeployedNode
from fabricgym._domain.fabric.gnmi import GnmiTlsMode
from fabricgym._infrastructure.fabric.nos_registry import default_nos_registry
from fabricgym._infrastructure.telemetry.docker_manager import TelemetryError
from fabricgym._infrastructure.telemetry.gnmi_profile import GnmiBuildContext, GnmiProfile
from fabricgym._infrastructure.telemetry.gnmic_models import GnmicCollectorConfig
from fabricgym._infrastructure.telemetry.managed_collector import SLOT_PORT, ManagedCollector

logger = structlog.get_logger(__name__)


class GnmiConfigError(Exception):
    """Invalid `gnmi` config on a DeployedNode (caught at preflight)."""


SUBSCRIBE_DEFAULT_INTERVAL_S = 5


def _profile(kind: str) -> GnmiProfile | None:
    """The kind's gNMI profile, or None when it is not collected from."""
    return default_nos_registry().telemetry_profile(kind)


def _require_profile(node: DeployedNode) -> GnmiProfile:
    profile = _profile(node.kind)
    if profile is None:
        raise GnmiConfigError(
            f"node {node.name!r}: kind={node.kind!r} is not gNMI-capable; "
            f"declare an explicit gnmi: block or use a supported kind "
            f"({sorted(default_nos_registry().telemetry_kinds())})"
        )
    return profile


# The sample intervals in this module apply only when telemetry.gnmi_stream_mode
# is "sample"; the default, "on-change", has no interval (see _stream_mode).

# gnmic's Prometheus output drops a metric not updated for `expiration` (60 s by
# default). An on-change stream sends nothing for a counter that does not change,
# so a queue's zero drop count or an idle port would vanish from /metrics after a
# minute and leave a hole where the value was still 0. "-1s" keeps every metric
# until gnmic exits (verified against gnmic latest, 2026-11-02: "0s" falls back to
# the 60 s default). Harmless in sample mode, which refreshes every metric anyway.
_NEVER_EXPIRE: Final = {"expiration": "-1s"}


def _stream_mode(sample_interval_s: int) -> dict[str, str]:
    """The mode keys of a stream subscription, per ``telemetry.gnmi_stream_mode``.

    ``on-change`` (the default) has the device push each update as it publishes
    it, so a subscription follows the device's own counter refresh. ``sample``
    asks for a snapshot every ``sample_interval_s`` (at least the kind's server
    minimum); a device's sample stream can repeat stale values while its
    counters change (seen on SONiC, ``fabricgym.sonic.telemetry``), and the
    on-change stream follows them. ``sample`` remains for a device whose
    on-change stream is broken.
    """
    from fabricgym._config.settings import get_settings

    if get_settings().telemetry.gnmi_stream_mode == "sample":
        return {
            "mode": "stream",
            "stream-mode": "sample",
            "sample-interval": f"{sample_interval_s}s",
        }
    return {"mode": "stream", "stream-mode": "on-change"}


def _prometheus_outputs(event_processors: Sequence[str] | None = None) -> dict[str, Any]:
    """The collector config's ``outputs`` block: the Prometheus output the
    exporter scrapes, applying ``event_processors`` in order when given."""
    prom: dict[str, Any] = {
        "type": "prometheus",
        "listen": f":{PROMETHEUS_PORT}",
        "path": "/metrics",
        "enable-metrics": True,
        **_NEVER_EXPIRE,
    }
    if event_processors is not None:
        prom["event-processors"] = list(event_processors)
    return {"prom": prom}


# The attached stack's default collector name (telemetry/attached/), and the
# fixed name every managed collector had before it was named per installation
# (managed_collector.py).
ATTACHED_CONTAINER_NAME = "fabricgym-gnmic"
GNMIC_IMAGE = "ghcr.io/openconfig/gnmic:0.50.0"
GNMI_EXPORTER_IMAGE = "fabricgym-gnmi-exporter:latest"
PROMETHEUS_PORT = SLOT_PORT

_CONTAINER_CERT_ROOT = "/etc/fabricgym/gnmi-certs"


def _container_cert_paths(node_name: str) -> dict[str, str]:
    """Container-internal cert file paths for a given node."""
    base = f"{_CONTAINER_CERT_ROOT}/{node_name}"
    return {
        "cert": f"{base}/client.cer",
        "key": f"{base}/client.key",
        "ca": f"{base}/ca.cer",
    }


def _target_tls_fields(node: DeployedNode) -> dict[str, object] | None:
    """Return the gnmic per-target TLS fields, or None for insecure targets.

    Emits *flat* keys (``tls-cert``, ``tls-key``, ``tls-ca``, ``skip-verify``)
    that get merged onto the target dict — gnmic 0.45 silently ignores the
    nested ``tls: {...}`` form here, leaving skip-verify unread and every
    self-signed SONiC cert rejected as "x509: unknown authority".

    Uses container-internal paths (the Subscribe gnmic runs in a Docker
    container; ``_gnmic_container_mounts`` wires the host paths in via
    docker run -v).
    """
    if node.gnmi is None or node.gnmi.tls_mode == GnmiTlsMode.INSECURE:
        return None
    paths = _container_cert_paths(node.name)
    if node.gnmi.tls_mode == GnmiTlsMode.SKIP_VERIFY:
        return {"skip-verify": True}
    if node.gnmi.tls_mode == GnmiTlsMode.MTLS_SKIP_VERIFY:
        return {
            "tls-cert": paths["cert"],
            "tls-key": paths["key"],
            "skip-verify": True,
        }
    # MTLS_VERIFY
    return {
        "tls-cert": paths["cert"],
        "tls-key": paths["key"],
        "tls-ca": paths["ca"],
    }


def _gnmic_container_mounts(
    devices: list[DeployedNode],
    credential_store: CredentialStore | None,
) -> list[str]:
    """Return `-v host_path:container_path:ro` argv pairs for mTLS material.

    Empty list when no device uses an mTLS mode — zero behavioral change
    for fabrics without TLS. Raises ``GnmiConfigError`` (via the resolver)
    on misconfigured nodes — same validation rules as the Get path.
    """
    mounts: list[str] = []
    for node in devices:
        if node.gnmi is None or node.gnmi.tls_mode in (
            GnmiTlsMode.INSECURE,
            GnmiTlsMode.SKIP_VERIFY,
        ):
            continue
        # Reuse the resolver's validation by calling it for its side effects
        # (it raises GnmiConfigError if credential_ref is bogus).
        _, _ = _resolve_gnmi_connection(node, credential_store)

        assert credential_store is not None and node.gnmi.credential_ref is not None
        cred = credential_store[node.gnmi.credential_ref]
        assert isinstance(cred, GnmiMtlsCredential)
        paths = _container_cert_paths(node.name)
        mounts += [
            "-v",
            f"{cred.client_cert_path}:{paths['cert']}:ro",
            "-v",
            f"{cred.client_key_path}:{paths['key']}:ro",
        ]
        if node.gnmi.tls_mode == GnmiTlsMode.MTLS_VERIFY:
            assert cred.ca_cert_path is not None  # resolver enforced this
            mounts += ["-v", f"{cred.ca_cert_path}:{paths['ca']}:ro"]
    return mounts


def _resolve_gnmi_connection(
    node: DeployedNode,
    credential_store: CredentialStore | None,
) -> tuple[str, list[str]]:
    """Return ``(host:port, gnmic_flags)`` for talking to ``node``'s gNMI.

    See ``docs/site/contributing/design/telemetry.md#gnmi-auth-and-tls``
    for the full behavior matrix.
    """
    if node.gnmi is None:
        return f"{node.control_address}:{_require_profile(node).port}", ["--insecure"]

    cfg = node.gnmi
    host_port = f"{node.control_address}:{cfg.port}"

    if cfg.tls_mode == GnmiTlsMode.INSECURE:
        return host_port, ["--insecure"]
    if cfg.tls_mode == GnmiTlsMode.SKIP_VERIFY:
        return host_port, ["--skip-verify"]

    # mTLS modes need a credential
    if cfg.credential_ref is None:
        raise GnmiConfigError(
            f"node {node.name!r}: tls_mode={cfg.tls_mode.value} requires credential_ref"
        )
    if credential_store is None or cfg.credential_ref not in credential_store:
        raise GnmiConfigError(
            f"node {node.name!r}: credential_ref={cfg.credential_ref!r} "
            f"not found in credential store"
        )
    cred = credential_store[cfg.credential_ref]
    if not isinstance(cred, GnmiMtlsCredential):
        raise GnmiConfigError(
            f"node {node.name!r}: credential_ref={cfg.credential_ref!r} "
            f"must be of method='gnmi_mtls', got {type(cred).__name__}"
        )

    flags = ["--tls-cert", cred.client_cert_path, "--tls-key", cred.client_key_path]
    if cfg.tls_mode == GnmiTlsMode.MTLS_SKIP_VERIFY:
        flags.append("--skip-verify")
    else:  # MTLS_VERIFY
        if cred.ca_cert_path is None:
            raise GnmiConfigError(
                f"node {node.name!r}: tls_mode=mtls-verify requires ca_cert_path "
                f"on credential {cfg.credential_ref!r}"
            )
        flags += ["--tls-ca", cred.ca_cert_path]
    return host_port, flags


def _build_gnmi_exporter_image() -> None:
    """Build the gnmi-exporter Docker image if not present."""
    # Check if image exists
    result = subprocess.run(
        ["docker", "image", "inspect", GNMI_EXPORTER_IMAGE],
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        return

    # Build from the workspace's telemetry/gnmi-exporter/ so this works
    # regardless of cwd (MCP server, tests, installed package).
    from fabricgym._config.installation.api import current

    build_dir = current().workspace / "telemetry" / "gnmi-exporter"
    if not build_dir.exists():
        raise FileNotFoundError(f"gnmi-exporter build dir not found: {build_dir}")

    logger.info("building_gnmi_exporter_image")
    subprocess.run(
        ["docker", "build", "-t", GNMI_EXPORTER_IMAGE, str(build_dir)],
        capture_output=True,
        text=True,
        check=True,
    )
    logger.info("gnmi_exporter_image_built")


ATTACHED_CONFIG_FILENAME = "gnmic.yaml"

# A line that starts a data-family sample in Prometheus text format.
_FRESH_SAMPLE_RE = re.compile(
    r"^(?:fabricgym_iface_|fabricgym_pfc_|fabricgym_queue_|gnmi_interface_)", re.MULTILINE
)


def _stage_attached_certs(
    devices: list[DeployedNode],
    credential_store: CredentialStore | None,
    config_dir: Path,
) -> None:
    """Copy mTLS material into config_dir/gnmi-certs/<node>/.

    The pre-provisioned collector bind-mounts config_dir at
    /etc/fabricgym, so staged files appear exactly at the
    _container_cert_paths locations the generated config references.
    Managed mode instead bind-mounts each file at container creation
    (_gnmic_container_mounts) — impossible through the host-daemon
    socket, which is the whole reason attached mode exists.
    """
    for node in devices:
        if node.gnmi is None or node.gnmi.tls_mode in (
            GnmiTlsMode.INSECURE,
            GnmiTlsMode.SKIP_VERIFY,
        ):
            continue
        _, _ = _resolve_gnmi_connection(node, credential_store)  # validation side effects
        assert credential_store is not None and node.gnmi.credential_ref is not None
        cred = credential_store[node.gnmi.credential_ref]
        assert isinstance(cred, GnmiMtlsCredential)
        dest = config_dir / "gnmi-certs" / node.name
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cred.client_cert_path, dest / "client.cer")
        shutil.copy2(cred.client_key_path, dest / "client.key")
        (dest / "client.key").chmod(0o600)
        if node.gnmi.tls_mode == GnmiTlsMode.MTLS_VERIFY:
            assert cred.ca_cert_path is not None
            shutil.copy2(cred.ca_cert_path, dest / "ca.cer")


def _wait_for_fresh_samples(exporter_url: str, timeout_seconds: float, container_name: str) -> None:
    """Poll the collector's own metrics endpoint until a data-family
    sample appears, raising TelemetryError on timeout.

    Freshness needs no timestamp logic here: a docker restart resets the
    collector's prometheus output to empty, so any data-family sample on
    the endpoint was received after the restart.
    """
    deadline = time.monotonic() + timeout_seconds
    last_error: str = ""
    while True:
        try:
            with urllib.request.urlopen(exporter_url, timeout=5) as resp:
                if _FRESH_SAMPLE_RE.search(resp.read().decode("utf-8", "replace")):
                    logger.info("gnmic_fresh_samples_verified", exporter_url=exporter_url)
                    return
        except OSError as e:  # connection refused while container restarts, etc.
            last_error = str(e)
        if time.monotonic() >= deadline:
            from fabricgym._infrastructure.telemetry import verification

            logs = verification.recent_gnmic_logs(container_name=container_name)
            raise TelemetryError(
                f"No fresh samples on {exporter_url} within {timeout_seconds:.0f}s "
                f"after restarting '{container_name}'"
                + (f" (last endpoint error: {last_error})" if last_error else "")
                + f".\nRecent collector logs:\n{logs}"
            )
        time.sleep(2.0)


class GnmicAdapter:
    """Manage gnmic container lifecycle for gNMI-based switch telemetry."""

    def _resolve_credentials(
        self, device: DeployedNode, sidecar_credentials: Optional[dict]
    ) -> tuple[str, str]:
        profile = _profile(device.kind)
        defaults = profile.default_credentials if profile is not None else {}
        username, password = defaults.get(device.kind, ("admin", "admin"))
        if sidecar_credentials:
            ssh = sidecar_credentials.get("ssh", {})
            username = ssh.get("user", username)
            password = ssh.get("password", password)
        return username, password

    def needs_polling(self, devices: list[DeployedNode]) -> bool:
        """Whether ``start`` will run the polling exporter for these devices.

        True when any device's kind lacks gNMI Subscribe.
        The stack manager reads it to pick the matching Prometheus scrape
        interval for the collector that is about to serve port 9116.
        """
        return any(not _require_profile(d).subscribe for d in devices)

    def _build_config_dict(
        self,
        devices: list[DeployedNode],
        sidecar_credentials: Optional[dict] = None,
        credential_store: CredentialStore | None = None,
    ) -> tuple[dict, str]:
        """Dispatch by device kind and build the collector config dict.

        Shared by ``generate_config`` (writes YAML to disk) and the typed
        ``build_gnmic_config`` (validates the dict, no disk access) so both
        paths produce byte-for-byte the same structure.

        Dispatches by profile:
        - a device mTLS-configured on a profile without mTLS support →
          ``GnmiConfigError`` naming the kind
        - a polling-only kind (none ships today) → polling exporter config
        - a profile with its own builder → that builder; it cannot share the
          config with another profile (raises ValueError)
        - otherwise → core's generic OpenConfig subscribe config
        """
        kinds = {d.kind for d in devices}
        for device in devices:
            profile = _require_profile(device)
            if (
                device.gnmi is not None
                and device.gnmi.tls_mode in (GnmiTlsMode.MTLS_SKIP_VERIFY, GnmiTlsMode.MTLS_VERIFY)
                and not profile.supports_mtls
            ):
                raise GnmiConfigError(
                    f"node {device.name!r}: kind {device.kind!r} cannot use "
                    f"tls_mode={device.gnmi.tls_mode.value}; its gNMI profile "
                    f"({profile.label}) has no mTLS support"
                )

        if self.needs_polling(devices):
            config = self._build_polling_config(
                devices, sidecar_credentials, credential_store=credential_store
            )
            return config, "polling"

        profiles: list[GnmiProfile] = []
        for device in devices:
            profile = _require_profile(device)
            if not any(profile is p for p in profiles):
                profiles.append(profile)
        builders = [
            (p, self._own_builder(p, sidecar_credentials, credential_store)) for p in profiles
        ]
        own = [(p, b) for p, b in builders if b is not None]
        if own and len(profiles) > 1:
            label = own[0][0].label
            others = ", ".join(p.label for p in profiles if p is not own[0][0])
            raise ValueError(
                f"Mixed kinds with {label} are not supported: {sorted(kinds)}. "
                f"The {label} gNMI profile builds its own collector config, so it "
                f"cannot share one with {others}."
            )
        if own:
            return own[0][1](devices), "subscribe"
        config = self._build_subscribe_config_generic(
            devices, sidecar_credentials, credential_store=credential_store
        )
        return config, "subscribe"

    def _build_context(
        self,
        sidecar_credentials: Optional[dict],
        credential_store: CredentialStore | None,
    ) -> GnmiBuildContext:
        """Core's helpers, bound to this config's credentials, for a profile's builder."""
        return GnmiBuildContext(
            resolve_connection=lambda node: _resolve_gnmi_connection(node, credential_store),
            tls_fields=lambda node: dict(_target_tls_fields(node) or {}),
            stream_mode=_stream_mode,
            credentials=lambda node: self._resolve_credentials(node, sidecar_credentials),
            outputs=_prometheus_outputs,
            config_error=GnmiConfigError,
            telemetry_error=TelemetryError,
        )

    def _own_builder(
        self,
        profile: GnmiProfile,
        sidecar_credentials: Optional[dict],
        credential_store: CredentialStore | None,
    ) -> Callable[[list[DeployedNode]], dict[str, Any]] | None:
        """The profile's own config builder, or None for the generic one."""
        build = profile.build
        if build is None:
            return None
        ctx = self._build_context(sidecar_credentials, credential_store)
        return lambda devices: build(devices, ctx)

    def generate_config(
        self,
        devices: list[DeployedNode],
        output_path: Path,
        sidecar_credentials: Optional[dict] = None,
        credential_store: CredentialStore | None = None,
    ) -> Path:
        """Write config YAML for the given devices.

        See ``_build_config_dict`` for the per-kind dispatch rules.
        """
        config, mode = self._build_config_dict(
            devices, sidecar_credentials, credential_store=credential_store
        )

        output_path.write_text(yaml.dump(config, default_flow_style=False))
        logger.info(
            "gnmic_config_written",
            path=str(output_path),
            targets=len(config.get("targets", {})),
            mode=mode,
        )
        return output_path

    def _build_polling_config(
        self,
        devices: list[DeployedNode],
        sidecar_credentials: Optional[dict],
        credential_store: CredentialStore | None = None,
    ) -> dict:
        """Polling-mode config (consumed by gnmi_exporter, not gnmic itself)."""
        targets = {}
        for device in devices:
            profile = _require_profile(device)
            address = f"{device.control_address}:{profile.port}"
            username, password = self._resolve_credentials(device, sidecar_credentials)
            entry: dict = {
                "username": username,
                "password": password,
                "insecure": True,
                "name": device.name,
            }
            prefix_target = profile.prefix_target
            if prefix_target:
                entry["target"] = prefix_target
            targets[address] = entry
        return {"targets": targets}

    def _build_subscribe_config_generic(
        self,
        devices: list[DeployedNode],
        sidecar_credentials: Optional[dict],
        credential_store: CredentialStore | None = None,
    ) -> dict:
        """Core's generic OpenConfig subscribe config, for a profile with no
        builder of its own. Includes the openconfig-qos paths.

        Currently emits ``insecure: true`` per target unconditionally. A
        profile's own builder can spread per-target TLS fields onto the target
        (``GnmiBuildContext.tls_fields``); this builder will follow the same
        pattern when a generic-profile lab grows a TLS posture. Until then,
        refuse TLS up front rather than silently downgrade.
        """
        for device in devices:
            if device.gnmi is not None and device.gnmi.tls_mode != GnmiTlsMode.INSECURE:
                raise GnmiConfigError(
                    f"node {device.name!r}: kind={device.kind!r} subscribe builder "
                    f"does not yet support tls_mode={device.gnmi.tls_mode.value}; "
                    f"only a gNMI profile with its own builder can use TLS today"
                )
        targets = {}
        profiles: list[GnmiProfile] = []
        for device in devices:
            profile = _require_profile(device)
            if not any(profile is p for p in profiles):
                profiles.append(profile)
            address = f"{device.control_address}:{profile.port}"
            username, password = self._resolve_credentials(device, sidecar_credentials)
            targets[address] = {
                "username": username,
                "password": password,
                "insecure": True,
                "name": device.name,
            }

        sample_interval_s = max(
            (p.min_sample_interval_s for p in profiles if p.min_sample_interval_s is not None),
            default=SUBSCRIBE_DEFAULT_INTERVAL_S,
        )
        sub_target = next((p.prefix_target for p in profiles if p.prefix_target), None)
        interface_sub: dict = {
            "paths": [
                "/openconfig-interfaces:interfaces/interface/state/counters",
                "/openconfig-interfaces:interfaces/interface/state/oper-status",
                "/openconfig-interfaces:interfaces/interface/ethernet/state/counters",
            ],
            **_stream_mode(sample_interval_s),
        }
        qos_sub: dict = {
            "paths": [
                "/openconfig-qos:qos/interfaces/interface/output/queues/queue/state",
                "/openconfig-qos:qos/interfaces/interface/input/virtual-output-queues/voq-interface/queues/queue/state",
            ],
            **_stream_mode(sample_interval_s),
        }
        if sub_target:
            interface_sub["target"] = sub_target
            qos_sub["target"] = sub_target
        return {
            "targets": targets,
            "subscriptions": {
                "interface_counters": interface_sub,
                "qos_counters": qos_sub,
            },
            "outputs": _prometheus_outputs(),
        }

    def refresh(
        self,
        devices: list[DeployedNode],
        config_dir: Path,
        credential_store: CredentialStore | None = None,
        container_name: str = ATTACHED_CONTAINER_NAME,
        exporter_url: str | None = None,
        timeout_seconds: float = 60.0,
    ) -> Path:
        """Attached-mode counterpart of generate_config()+start(): write
        config (and mTLS material) into the pre-provisioned collector's
        bind-mounted directory, docker-restart it by name, and fail loudly
        unless fresh samples appear on its metrics endpoint.

        Restart-by-name carries no mount paths, so it is safe through the
        host-daemon socket that breaks docker run -v (see the
        collector-placement addendum in the sonic-mgmt integration docs).
        """
        config_dir.mkdir(parents=True, exist_ok=True)
        _stage_attached_certs(devices, credential_store, config_dir)
        config_path = self.generate_config(
            devices,
            config_dir / ATTACHED_CONFIG_FILENAME,
            credential_store=credential_store,
        )
        try:
            subprocess.run(
                ["docker", "restart", container_name], capture_output=True, text=True, check=True
            )
        except subprocess.CalledProcessError as e:
            raise TelemetryError(
                f"Failed to restart collector container '{container_name}'"
                f" (exit code {e.returncode}): {e.stderr}"
            ) from e
        logger.info("gnmic_refreshed", container=container_name, config=str(config_path))
        _wait_for_fresh_samples(
            exporter_url or f"http://localhost:{PROMETHEUS_PORT}/metrics",
            timeout_seconds,
            container_name,
        )
        return config_path

    def start(
        self,
        config_path: Path | None,
        devices: list[DeployedNode],
        credential_store: CredentialStore | None = None,
        collector: ManagedCollector | None = None,
    ) -> None:
        """Start this installation's managed collector for ``devices``.

        First clears the host's collector slot (``ManagedCollector.claim_slot``):
        a previous collector of this installation, or another installation's
        whose run has ended, is removed; any other running collector refuses
        the start with ``TelemetryError`` and nothing is removed.

        Args:
            config_path: The config ``generate_config`` wrote.
            devices: The switches to collect from.
            credential_store: Holds the mTLS material nodes' ``gnmi`` blocks name.
            collector: The container to start; None means this installation's,
                with ``config_path``'s directory as its telemetry project.
        """
        polling = self.needs_polling(devices)
        if polling and any(
            n.gnmi is not None and n.gnmi.tls_mode != GnmiTlsMode.INSECURE for n in devices
        ):
            raise GnmiConfigError(
                "Polling adapter does not yet support TLS; "
                "only subscribe-capable devices can use gnmi.tls_mode != insecure"
            )
        assert config_path is not None
        if collector is None:
            collector = ManagedCollector(config_path.parent)
        collector.claim_slot()
        if polling:
            self._start_polling(config_path, collector)
        else:
            self._start_subscribe(config_path, devices, credential_store, collector)

    def _start_subscribe(
        self,
        config_path: Path,
        devices: list[DeployedNode],
        credential_store: CredentialStore | None,
        collector: ManagedCollector,
    ) -> None:
        """Start gnmic in subscribe mode (for devices with full gNMI support)."""
        mounts = _gnmic_container_mounts(devices, credential_store)
        cmd = [
            "docker",
            "run",
            "-d",
            "--name",
            collector.name,
            *collector.label_args(),
            "--network",
            "host",
            "-v",
            f"{config_path.resolve()}:/app/gnmic.yaml:ro",
            *mounts,
            GNMIC_IMAGE,
            "subscribe",
            "--config",
            "/app/gnmic.yaml",
            "--log",
        ]
        subprocess.run(cmd, capture_output=True, text=True, check=True)
        logger.info("gnmic_started", container=collector.name, mode="subscribe")

    def _start_polling(self, config_path: Path, collector: ManagedCollector) -> None:
        """Start gnmi_exporter in polling mode (for sonic-vs and similar)."""
        _build_gnmi_exporter_image()

        cmd = [
            "docker",
            "run",
            "-d",
            "--name",
            collector.name,
            *collector.label_args(),
            "--network",
            "host",
            "-v",
            f"{config_path.resolve()}:/app/gnmi_exporter.yaml:ro",
            "-e",
            "GNMI_CONFIG=/app/gnmi_exporter.yaml",
            "-e",
            f"PORT={PROMETHEUS_PORT}",
            GNMI_EXPORTER_IMAGE,
        ]
        subprocess.run(cmd, capture_output=True, text=True, check=True)
        logger.info("gnmic_started", container=collector.name, mode="polling")


def build_gnmic_config(
    devices: list[DeployedNode],
    credential_store: CredentialStore | None = None,
) -> GnmicCollectorConfig:
    """The gnmic collector config as a typed object (no file written).

    Validates the exact same dict ``generate_config`` writes to YAML — both
    go through ``GnmicAdapter._build_config_dict``.

    Use it to inspect or test what the collector would be given without
    starting anything. It is not offline for every kind: physical SONiC
    devices get a live gNMI Get per device to map port names to counter
    ids, which fails if a switch is unreachable.

    Args:
        devices: The switches to collect from: the nodes whose ``telemetry``
            declares ``gnmi``. Physical SONiC may not be mixed with other kinds.
        credential_store: Holds the mTLS credentials that devices' ``gnmi``
            blocks reference; None suffices when no device needs mTLS.

    Raises:
        ValueError: The devices mix physical SONiC with other kinds.

    Since: v1.0.0
    """
    adapter = GnmicAdapter()
    raw, _mode = adapter._build_config_dict(devices, credential_store=credential_store)
    return GnmicCollectorConfig.model_validate(raw)
