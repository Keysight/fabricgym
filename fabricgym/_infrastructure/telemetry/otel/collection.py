"""Per-run collector lifecycle (docs/site/contributing/design/otel-collection.md#lifecycle).

``start`` -> workload -> ``stop`` (or ``abort`` on any workload exception).
FabricGym-owned failures raise; mid-run sink trouble becomes manifest warnings.
"""

from __future__ import annotations

import hashlib
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import astuple
from pathlib import Path
from typing import Any

import pyarrow as pa
import structlog
import yaml

from fabricgym._application.exceptions import TelemetryError
from fabricgym._config.settings import OtelSettings
from fabricgym._domain.fabric.credentials import CredentialStore
from fabricgym._domain.otel import OtelDatapoint, OtelReport, SpanData
from fabricgym._infrastructure.telemetry.otel.collector_config import (
    CONTAINER_OTEL_DIR,
    CollectorPorts,
    render_collector_config,
)
from fabricgym._infrastructure.telemetry.otel.counters import CollectorCounters, fetch_counters
from fabricgym._infrastructure.telemetry.otel.encode import encode_spans
from fabricgym._infrastructure.telemetry.otel.reader import read_otel_table
from fabricgym._infrastructure.telemetry.otel.schema import (
    COLLECTOR_IMAGE,
    COLLECTOR_VERSION,
    SCHEMA_VERSION,
    SIGNAL_TABLES,
    SIGNALS,
)
from fabricgym._infrastructure.telemetry.otel.sinks import (
    OtelConfigError,
    check_sink_config,
    resolve_sink_env,
    run_preflights,
)
from fabricgym._infrastructure.telemetry.otel.tailer import SpoolTailer
from fabricgym._infrastructure.telemetry.otel.writer import compact_all, compress_spool
from fabricgym._results.run_scope import run_marker_is_stale as _marker_is_stale

logger = structlog.get_logger(__name__)

MARKER_LABEL = "fabricgym.otel.marker"
_CONFIG_IN_CONTAINER = f"--config={CONTAINER_OTEL_DIR}/collector/collector.yaml"
# What a docker call raises when docker itself is missing, hung or broken.
_DOCKER_ERRORS = (OSError, subprocess.SubprocessError)


class OtelLossError(TelemetryError):
    """The durable OTLP path lost data; the run fails."""


class DockerCli:
    def run(
        self,
        *args: str,
        check: bool = False,
        timeout: float = 60,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["docker", *args],
            capture_output=True,
            text=True,
            errors="replace",  # collector logs need not be UTF-8
            check=check,
            timeout=timeout,
            env={**os.environ, **(env or {})},
        )


def _free_ports(count: int) -> list[int]:
    """``count`` distinct free ports: every socket stays bound until all are
    picked, so the kernel cannot hand the same port out twice."""
    sockets: list[socket.socket] = []
    try:
        for _ in range(count):
            s = socket.socket()
            sockets.append(s)
            s.bind(("127.0.0.1", 0))
        return [int(s.getsockname()[1]) for s in sockets]
    finally:
        for s in sockets:
            s.close()


_NAME_PREFIX = "fabricgym-otelcol-"
_UNSAFE_NAME_CHARS = re.compile(r"[^a-zA-Z0-9_.-]+")


def container_name_for(run_id: str, marker: Path) -> str:
    """Docker-safe, unique per run directory.

    Run ids are unique only within one results tree, so the name carries a
    short hash of the run's absolute marker path; free-form ids (spaces,
    ``/``, ``:``) are folded to Docker's name alphabet. The marker label keeps
    the real path."""
    safe = _UNSAFE_NAME_CHARS.sub("-", run_id).strip("-.")[:64] or "run"
    digest = hashlib.sha256(str(marker).encode()).hexdigest()[:8]
    return f"{_NAME_PREFIX}{safe}-{digest}"


def _http_get(url: str, timeout: float = 2.0) -> int:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:  # noqa: S310 - localhost
            return int(r.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except OSError:
        return 0


def _http_post(url: str, body: bytes, timeout: float = 5.0) -> int:
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as r:  # noqa: S310 - localhost
            return int(r.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except OSError:
        return 0


class OtelCollection:
    def __init__(
        self,
        *,
        run_dir: Path,
        run_id: str,
        settings: OtelSettings,
        credential_store: CredentialStore | None = None,
        docker: DockerCli | None = None,
        host_network: bool | None = None,
        http_get: Callable[..., int] = _http_get,
        http_post: Callable[..., int] = _http_post,
        counters: Callable[..., CollectorCounters] = fetch_counters,
    ) -> None:
        self._run_dir = run_dir
        self._otel_dir = run_dir / "telemetry" / "otel"
        # Absolute: the sweep in another process (other cwd) checks this path.
        self._marker = (run_dir.parent / f".in_progress.{run_dir.name}").resolve()
        self._settings = settings
        self._docker = docker or DockerCli()
        self._host_network = (
            sys.platform.startswith("linux") if host_network is None else host_network
        )
        self._http_get, self._http_post, self._counters = http_get, http_post, counters
        self.container_name = container_name_for(run_id, self._marker)
        self.ports = CollectorPorts(*_free_ports(4))
        for sink in settings.sinks:
            check_sink_config(sink)
        self._env = resolve_sink_env(settings.sinks, credential_store)
        self._config = render_collector_config(
            ports=self.ports,
            run_id=run_id,
            sinks=settings.sinks,
            bind_host="127.0.0.1" if self._host_network else "0.0.0.0",
        )
        self._subs: list[tuple[list[str], Callable[[OtelDatapoint], None]]] = []
        self._tailer: SpoolTailer | None = None
        self._container_started = False
        self._finished = False

    # -- OtelRun -----------------------------------------------------------
    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.ports.otlp_http}"

    def subscribe(
        self, metric_names: Iterable[str], callback: Callable[[OtelDatapoint], None]
    ) -> None:
        names = list(metric_names)
        self._subs.append((names, callback))
        if self._tailer is not None:
            self._tailer.subscribe(names, callback)

    def sync(self, timeout: float | None = None) -> None:
        tailer = self._require_tailer()
        limit = timeout if timeout is not None else self._settings.sync_timeout_s
        deadline = time.monotonic() + limit
        while True:
            tailer.check()
            counters = self._fetch_counters()
            accepted = {s: counters.receiver_accepted(s) for s in SIGNALS}
            spooled = {s: counters.exporter_sent(s, f"file/{s}") for s in SIGNALS}
            decoded = tailer.drain()
            if all(accepted[s] == spooled[s] == decoded[s] for s in SIGNALS):
                tailer.roll_now()
                tailer.check()
                return
            if time.monotonic() > deadline:
                raise TelemetryError(
                    f"OTLP sync timed out after {limit}s: accepted={accepted} "
                    f"spooled={spooled} decoded={decoded}"
                )
            time.sleep(0.1)

    def read(self, table: str) -> pa.Table:
        return read_otel_table(self._run_dir, table)

    def emit_spans(self, spans: Sequence[SpanData]) -> None:
        if not spans:
            return
        status = self._http_post(f"{self.endpoint}/v1/traces", encode_spans(spans))
        if not 200 <= status < 300:
            reason = "collector unreachable" if status == 0 else f"HTTP {status}"
            raise TelemetryError(
                f"emitting {len(spans)} span(s) to the OTLP collector failed: {reason}"
            )

    # -- lifecycle -----------------------------------------------------------
    @property
    def _metrics_url(self) -> str:
        return f"http://127.0.0.1:{self.ports.metrics}/metrics"

    def _require_tailer(self) -> SpoolTailer:
        if self._tailer is None:
            raise RuntimeError("OtelCollection is not started")
        return self._tailer

    def _fetch_counters(self) -> CollectorCounters:
        try:
            return self._counters(self._metrics_url)
        except OSError as exc:
            raise TelemetryError(
                f"OTLP collector stopped responding: {exc}\n{self._log_tail()}"
            ) from exc
        except ValueError as exc:  # the metrics port answered with something else
            raise TelemetryError(
                f"OTLP collector served unexpected metrics: {exc}\n{self._log_tail()}"
            ) from exc

    def _docker_run(
        self, *args: str, timeout: float = 60, **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        """A docker call whose own failure (missing binary, hang) is a TelemetryError."""
        try:
            return self._docker.run(*args, timeout=timeout, **kwargs)
        except _DOCKER_ERRORS as exc:
            raise TelemetryError(f"docker {args[0]} failed: {exc}") from exc

    def _env_args(self) -> list[str]:
        return [arg for var in sorted(self._env) for arg in ("-e", var)]

    def _preflight(self) -> None:
        run_preflights(self._settings.sinks, self._env)

    def start(self) -> None:
        try:
            self._start()
        except BaseException:
            self.abort()
            raise

    def _start(self) -> None:
        for sub in ("spool", "parts", "collector"):
            (self._otel_dir / sub).mkdir(parents=True, exist_ok=True)
        (self._otel_dir / "collector" / "collector.yaml").write_text(
            yaml.safe_dump(self._config, sort_keys=False)
        )
        user = f"{os.getuid()}:{os.getgid()}"
        mount = f"{self._otel_dir.resolve()}:{CONTAINER_OTEL_DIR}"
        validate = self._docker_run(
            "run", "--rm", "--user", user, "-v", mount, *self._env_args(),
            COLLECTOR_IMAGE, "validate", _CONFIG_IN_CONTAINER,
            env=self._env, timeout=180,
        )  # fmt: skip
        if validate.returncode != 0:
            raise OtelConfigError(
                "collector config is invalid:\n" + (validate.stderr or validate.stdout)[-4000:]
            )
        self._preflight()
        self._sweep_stale()
        if self._host_network:
            net = ["--network", "host"]
        else:
            net = [a for p in astuple(self.ports) for a in ("-p", f"127.0.0.1:{p}:{p}")]
        self._container_started = True  # a timed-out `run -d` may still have created it
        result = self._docker_run(
            "run", "-d", "--name", self.container_name,
            "--label", f"{MARKER_LABEL}={self._marker}",
            "--user", user, "-v", mount, *self._env_args(), *net,
            COLLECTOR_IMAGE, _CONFIG_IN_CONTAINER,
            env=self._env, timeout=180,
        )  # fmt: skip
        if result.returncode != 0:
            raise TelemetryError(f"OTLP collector failed to start: {result.stderr.strip()}")
        self._wait_healthy()
        status = self._http_post(f"{self.endpoint}/v1/metrics", b"{}")
        if not 200 <= status < 300:
            raise TelemetryError(
                f"OTLP collector rejected the endpoint probe (HTTP {status}):\n{self._log_tail()}"
            )
        self._tailer = SpoolTailer(
            self._otel_dir / "spool", self._otel_dir / "parts", self._settings.roll_interval_s
        )
        for names, callback in self._subs:
            self._tailer.subscribe(names, callback)
        self._tailer.start()
        logger.info("otel_collector_started", container=self.container_name, endpoint=self.endpoint)

    def _running(self) -> bool:
        res = self._docker_run("inspect", "-f", "{{.State.Running}}", self.container_name)
        return res.returncode == 0 and res.stdout.strip() == "true"

    def _log_tail(self, lines: int = 50) -> str:
        """The collector's last log lines, for error messages; never raises."""
        try:
            res = self._docker.run("logs", "--tail", str(lines), self.container_name)
        except Exception as exc:  # noqa: BLE001 - only decorates another error
            return f"(collector log unavailable: {exc})"
        return (res.stdout + res.stderr).strip()

    def _wait_healthy(self) -> None:
        deadline = time.monotonic() + self._settings.start_timeout_s
        while time.monotonic() < deadline:
            if not self._running():
                raise TelemetryError(f"OTLP collector exited during start:\n{self._log_tail()}")
            if self._http_get(f"http://127.0.0.1:{self.ports.health}/") == 200:
                return
            time.sleep(0.25)
        raise TelemetryError(
            f"OTLP collector not healthy within {self._settings.start_timeout_s}s:\n{self._log_tail()}"
        )

    def _sweep_stale(self) -> None:
        """Remove stale collectors, and a leftover of our own (same name and
        marker). A same-name container with another live marker is left alone:
        the ``docker run --name`` that follows then fails loudly instead of
        killing another run's collector."""
        res = self._docker_run(
            "ps", "-a", "--filter", f"name={_NAME_PREFIX}",
            "--format", f'{{{{.Names}}}}\t{{{{.Label "{MARKER_LABEL}"}}}}',
        )  # fmt: skip
        for line in res.stdout.splitlines():
            name, _, raw_marker = line.partition("\t")
            marker = raw_marker.strip()
            ours = name == self.container_name and marker == str(self._marker)
            if ours or _marker_is_stale(marker):
                self._docker_run("rm", "-f", name)
                logger.info("otel_stale_collector_removed", container=name)

    def _save_logs(self) -> None:
        res = self._docker.run("logs", self.container_name)
        (self._otel_dir / "collector" / "collector.log").write_text(res.stdout + res.stderr)

    def _remove_container(self) -> None:
        try:
            self._docker.run("rm", "-f", self.container_name)
        except Exception as exc:  # noqa: BLE001 - teardown must not mask the real outcome
            logger.warning(
                "otel_collector_remove_failed", container=self.container_name, error=str(exc)
            )

    def _drain_sinks(self) -> dict[str, list[str]]:
        """Wait until each sink exporter has handled (sent or failed) every
        spooled item: otlp_json_file drops its unread tail on SIGTERM.

        Compared against the sink exporter, not the otlp_json_file receiver: on
        the pinned image that receiver's ``accepted_metric_points`` counts
        metrics, not data points, so it never equals the spool's point count.

        Returns the lag still outstanding at the deadline, per sink."""
        signals = {s for sink in self._settings.sinks for s in sink.signals}
        if not signals:
            return {}
        deadline = time.monotonic() + self._settings.sink_drain_timeout_s
        while True:
            c = self._fetch_counters()
            behind: dict[str, list[str]] = {}
            for s in sorted(signals):
                spooled = c.exporter_sent(s, f"file/{s}")
                for sink in self._settings.sinks:
                    if s not in sink.signals:
                        continue
                    lag = behind.setdefault(sink.name, [])
                    exp = f"{sink.exporter}/{sink.name}"
                    done = (
                        c.exporter_sent(s, exp)
                        + c.exporter_send_failed(s, exp)
                        + c.exporter_enqueue_failed(s, exp)
                    )
                    if done < spooled:
                        lag.append(
                            f"{s}: sink {sink.name!r} handled {done} of {spooled} spooled items"
                        )
            if not any(behind.values()) or time.monotonic() > deadline:
                return {
                    name: [f"OTLP sink drain incomplete at stop: {b}" for b in lag]
                    for name, lag in behind.items()
                }
            time.sleep(0.2)

    def _sink_results(self, c: CollectorCounters, drain: Mapping[str, list[str]]) -> dict[str, Any]:
        results: dict[str, Any] = {}
        for sink in self._settings.sinks:
            exp = f"{sink.exporter}/{sink.name}"
            per_signal = {}
            warnings = list(drain.get(sink.name, []))
            for s in sink.signals:
                sent = c.exporter_sent(s, exp)
                failed = c.exporter_send_failed(s, exp) + c.exporter_enqueue_failed(s, exp)
                per_signal[s] = {"sent": sent, "failed": failed}
                if failed:
                    warnings.append(f"OTLP sink {sink.name!r} failed to deliver {failed} {s} items")
            results[sink.name] = {
                "exporter": sink.exporter,
                "signals": per_signal,
                "warnings": warnings,
            }
        return results

    def stop(self) -> OtelReport:
        if self._finished:
            raise RuntimeError("OtelCollection already stopped")
        tailer = self._require_tailer()
        try:
            self.sync()
            drain = self._drain_sinks()
            counters = self._fetch_counters()
        except BaseException:
            self.abort()
            raise
        try:
            return self._finish(tailer, counters, drain)
        finally:
            self._remove_container()
            self._finished = True

    def _finish(
        self,
        tailer: SpoolTailer,
        counters: CollectorCounters,
        drain: Mapping[str, list[str]],
    ) -> OtelReport:
        warnings: list[str] = []
        try:
            self._docker.run("stop", "-t", "30", self.container_name, timeout=60)
        except _DOCKER_ERRORS as exc:
            warnings.append(f"OTLP collector did not stop cleanly: {exc}")
        try:
            self._save_logs()
        except _DOCKER_ERRORS as exc:
            warnings.append(f"OTLP collector log capture failed: {exc}")
        failures: list[str] = []
        try:
            tailer.stop()
        except TelemetryError as exc:
            failures.append(str(exc))
        decoded = dict(tailer.decoded)
        rows = tailer.rows_written()
        signals_block: dict[str, Any] = {}
        for s in SIGNALS:
            accepted = counters.receiver_accepted(s)
            spooled = counters.exporter_sent(s, f"file/{s}")
            refused = counters.receiver_refused(s)
            failed = counters.exporter_send_failed(s, f"file/{s}")
            written = sum(rows[t] for t in SIGNAL_TABLES[s])
            signals_block[s] = {
                "accepted": accepted,
                "spooled": spooled,
                "decoded": decoded[s],
                "refused": refused,
            }
            if refused:
                failures.append(f"{s}: collector refused {refused} items (memory_limiter)")
            if failed:
                failures.append(f"{s}: file/{s} failed to write {failed} items")
            if accepted != spooled:
                failures.append(f"{s}: accepted {accepted} but spooled {spooled}")
            if decoded[s] < spooled:
                failures.append(f"{s}: spooled {spooled} but decoded {decoded[s]}")
            if written != decoded[s]:
                failures.append(f"{s}: decoded {decoded[s]} items but wrote {written} rows")
        sinks_block = self._sink_results(counters, drain)
        tables: dict[str, int] = {}
        try:
            tables = compact_all(self._otel_dir)
            compress_spool(self._otel_dir / "spool")
        except Exception as exc:  # parts and spool are kept for triage
            failures.append(f"compaction failed: {exc}")
        if failures:
            raise OtelLossError("durable OTLP path lost data:\n  " + "\n  ".join(failures))
        for entry in sinks_block.values():
            for warning in entry["warnings"]:
                if warning not in warnings:
                    warnings.append(warning)
        block = {
            "status": "ok",
            "schema_version": SCHEMA_VERSION,
            "collector_version": COLLECTOR_VERSION,
            "collector_image": COLLECTOR_IMAGE,
            "endpoint": self.endpoint,
            "signals": signals_block,
            "tables": tables,
            "sinks": sinks_block,
        }
        return OtelReport(manifest_block=block, warnings=tuple(warnings))

    def abort(self) -> None:
        """Best-effort teardown on any failure path; keeps spool and parts. Never raises."""
        if self._finished:
            return
        self._finished = True
        if self._tailer is not None:
            try:
                self._tailer.stop(raise_errors=False)
            except Exception as exc:  # noqa: BLE001 - abort must not raise
                logger.warning("otel_tailer_abort_failed", error=str(exc))
        if self._container_started:
            try:
                self._save_logs()
            except Exception as exc:  # noqa: BLE001
                logger.warning("otel_log_capture_failed", error=str(exc))
        self._remove_container()
