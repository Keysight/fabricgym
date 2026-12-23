"""OtelCollection with fake docker/HTTP/counters; the spool is written by the test."""

import http.server
import json
import os
import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

import pytest

from fabricgym._application.exceptions import TelemetryError
from fabricgym._config.settings import OtelSettings
from fabricgym._domain.otel import SpanData, SpanEvent
from fabricgym._infrastructure.telemetry.otel import collection, mapping
from fabricgym._infrastructure.telemetry.otel.collection import OtelCollection, OtelLossError
from fabricgym._infrastructure.telemetry.otel.counters import parse_counters
from fabricgym._infrastructure.telemetry.otel.schema import (
    COLLECTOR_IMAGE,
    DATA_TABLES,
    SIGNALS,
    arrow_schema,
)

pytestmark = pytest.mark.unit


class FakeDocker:
    def __init__(self, run_rc=0, running=True):
        self.calls: list[tuple[str, ...]] = []
        self.envs: list[dict] = []
        self.run_rc, self.running = run_rc, running
        self.ps_output = ""

    def run(self, *args, check=False, timeout=60, env=None):
        self.calls.append(args)
        self.envs.append(dict(env or {}))
        out, rc = "", 0
        if args[0] == "run" and "validate" not in args:
            rc = self.run_rc
        elif args[0] == "inspect":
            out = "true" if self.running else "false"
        elif args[0] == "logs":
            out = "collector log line\n"
        elif args[0] == "ps":
            out = self.ps_output
        return subprocess.CompletedProcess(args, rc, out, "docker said no" if rc else "")

    def verbs(self):
        return [c[0] for c in self.calls]


class FakeCounters:
    """Counters derived from what the test wrote into the spool."""

    def __init__(self):
        self.accepted = {"metrics": 0, "logs": 0, "traces": 0}
        self.spooled: dict[str, int] = {}  # overrides: file/<signal> sent != accepted
        self.refused = 0
        self.extra = ""

    def __call__(self, url, timeout=5.0):
        lines = []
        names = {"metrics": "metric_points", "logs": "log_records", "traces": "spans"}
        for s, n in self.accepted.items():
            lines.append(
                f'otelcol_receiver_accepted_{names[s]}{{receiver="otlp",transport="http"}} {n}'
            )
            sent = self.spooled.get(s, n)
            lines.append(f'otelcol_exporter_sent_{names[s]}{{exporter="file/{s}"}} {sent}')
        lines.append(f'otelcol_receiver_refused_metric_points{{receiver="otlp"}} {self.refused}')
        return parse_counters("\n".join(lines) + "\n" + self.extra)


def _gauge_line(n):
    req = {
        "resourceMetrics": [
            {
                "resource": {},
                "scopeMetrics": [
                    {
                        "scope": {},
                        "metrics": [
                            {
                                "name": "train.epoch.duration",
                                "gauge": {
                                    "dataPoints": [
                                        {"timeUnixNano": str(i + 1), "asDouble": 1.0}
                                        for i in range(n)
                                    ]
                                },
                            }
                        ],
                    }
                ],
            }
        ]
    }
    return json.dumps(req) + "\n"


def _make(
    tmp_path, docker=None, counters=None, settings=None, health=200, post=200, http_post=None
):
    run_dir = tmp_path / "runs" / "2026-10-05T00-00-00"
    run_dir.mkdir(parents=True)
    (tmp_path / "runs" / ".in_progress.2026-10-05T00-00-00").write_text("1\n")
    return OtelCollection(
        run_dir=run_dir,
        run_id=run_dir.name,
        settings=settings or OtelSettings(roll_interval_s=60, start_timeout_s=1, sync_timeout_s=2),
        docker=docker or FakeDocker(),
        host_network=True,
        http_get=lambda url, timeout=2.0: health,
        http_post=http_post or (lambda url, body, timeout=5.0: post),
        counters=counters or FakeCounters(),
    ), run_dir


def test_endpoint_is_fixed_at_construction(tmp_path):
    otel, _ = _make(tmp_path)
    assert otel.endpoint == f"http://127.0.0.1:{otel.ports.otlp_http}"
    assert (
        len({otel.ports.otlp_http, otel.ports.otlp_grpc, otel.ports.metrics, otel.ports.health})
        == 4
    )


def test_start_validates_then_runs_pinned_image(tmp_path):
    docker = FakeDocker()
    otel, run_dir = _make(tmp_path, docker=docker)
    otel.start()
    try:
        otel_dir = run_dir / "telemetry" / "otel"
        assert (otel_dir / "spool").is_dir() and (
            otel_dir / "collector" / "collector.yaml"
        ).exists()
        validate = next(c for c in docker.calls if "validate" in c)
        assert COLLECTOR_IMAGE in validate
        run = next(c for c in docker.calls if c[0] == "run" and "-d" in c)
        assert ("--name", otel.container_name) == run[run.index("--name") : run.index("--name") + 2]
        assert otel.container_name.startswith("fabricgym-otelcol-2026-10-05T00-00-00-")
        assert "--network" in run and "host" in run
        assert any(a.startswith("fabricgym.otel.marker=") for a in run)
        assert run[-1] == "--config=/otel/collector/collector.yaml"
    finally:
        otel.abort()


def test_start_reports_log_tail_when_collector_exits(tmp_path):
    docker = FakeDocker(running=False)
    otel, _ = _make(tmp_path, docker=docker, health=0)
    with pytest.raises(TelemetryError, match="collector log line"):
        otel.start()
    assert ("rm", "-f", otel.container_name) in docker.calls


def test_start_fails_when_endpoint_probe_rejected(tmp_path):
    otel, _ = _make(tmp_path, post=503)
    with pytest.raises(TelemetryError, match="probe"):
        otel.start()


def test_failed_docker_run_is_telemetry_error(tmp_path):
    otel, _ = _make(tmp_path, docker=FakeDocker(run_rc=125))
    with pytest.raises(TelemetryError, match="docker said no"):
        otel.start()


def test_sync_waits_for_counters_and_tailer(tmp_path):
    counters = FakeCounters()
    otel, run_dir = _make(tmp_path, counters=counters)
    otel.start()
    try:
        spool = run_dir / "telemetry" / "otel" / "spool" / "metrics.jsonl"
        spool.write_text(_gauge_line(3))
        counters.accepted["metrics"] = 3
        otel.sync()
        assert otel.read("otel_metrics_gauge").num_rows == 3
        # The collector now reports 5 accepted and spooled, but the spool file
        # holds only 3: the tailer can never decode the other 2 -> timeout.
        counters.accepted["metrics"] = 5
        with pytest.raises(TelemetryError, match="sync timed out"):
            otel.sync(timeout=0.3)
    finally:
        otel.abort()


def test_sync_when_collector_dies_is_telemetry_error(tmp_path):
    def dead(url, timeout=5.0):
        raise ConnectionRefusedError("refused")

    otel, _ = _make(tmp_path, counters=dead)
    otel.start()
    try:
        with pytest.raises(TelemetryError, match="stopped responding"):
            otel.sync(timeout=0.3)
    finally:
        otel.abort()


def test_stop_compacts_compresses_and_reports(tmp_path):
    counters = FakeCounters()
    docker = FakeDocker()
    otel, run_dir = _make(tmp_path, docker=docker, counters=counters)
    seen = []
    otel.subscribe(["train.epoch.duration"], seen.append)
    otel.start()
    (run_dir / "telemetry" / "otel" / "spool" / "metrics.jsonl").write_text(_gauge_line(4))
    counters.accepted["metrics"] = 4
    report = otel.stop()
    otel_dir = run_dir / "telemetry" / "otel"
    assert (otel_dir / "otel_metrics_gauge.parquet").exists()
    assert not (otel_dir / "parts").exists()
    assert (otel_dir / "spool" / "metrics.jsonl.zst").exists()
    assert (otel_dir / "collector" / "collector.log").read_text().startswith("collector log line")
    assert report.manifest_block["signals"]["metrics"] == {
        "accepted": 4,
        "spooled": 4,
        "decoded": 4,
        "refused": 0,
    }
    assert report.manifest_block["tables"] == {"otel_metrics_gauge": 4}
    assert report.manifest_block["collector_image"] == COLLECTOR_IMAGE
    assert report.warnings == ()
    assert len(seen) == 4
    assert ("stop", "-t", "30", otel.container_name) in docker.calls
    assert ("rm", "-f", otel.container_name) in docker.calls


def test_idle_run_reports_zero_and_writes_no_tables(tmp_path):
    otel, run_dir = _make(tmp_path)
    otel.start()
    report = otel.stop()
    assert report.manifest_block["tables"] == {}
    assert not list((run_dir / "telemetry" / "otel").glob("*.parquet"))
    signals = report.manifest_block["signals"]
    assert set(signals) == set(SIGNALS)
    for counts in signals.values():
        assert counts == {"accepted": 0, "spooled": 0, "decoded": 0, "refused": 0}
    for table in DATA_TABLES:
        empty = otel.read(table)
        assert empty.num_rows == 0
        assert empty.schema == arrow_schema(table)


def test_refused_points_fail_the_run_after_cleanup(tmp_path):
    counters = FakeCounters()
    docker = FakeDocker()
    otel, _ = _make(tmp_path, docker=docker, counters=counters)
    otel.start()
    counters.refused = 2
    with pytest.raises(OtelLossError, match="refused"):
        otel.stop()
    assert ("rm", "-f", otel.container_name) in docker.calls


def test_file_exporter_send_failures_fail_the_run(tmp_path):
    counters = FakeCounters()
    otel, _ = _make(tmp_path, counters=counters)
    otel.start()
    counters.extra = 'otelcol_exporter_send_failed_log_records{exporter="file/logs"} 1\n'
    with pytest.raises(OtelLossError, match="file/logs"):
        otel.stop()


def test_abort_is_idempotent_and_keeps_data(tmp_path):
    docker = FakeDocker()
    otel, run_dir = _make(tmp_path, docker=docker)
    otel.start()
    (run_dir / "telemetry" / "otel" / "spool" / "metrics.jsonl").write_text(_gauge_line(1))
    otel.abort()
    otel.abort()
    assert (run_dir / "telemetry" / "otel" / "spool" / "metrics.jsonl").exists()
    assert docker.verbs().count("rm") == 1


def test_sweep_removes_only_stale_labelled_containers(tmp_path):
    docker = FakeDocker()
    live_marker = tmp_path / "live"
    live_marker.write_text(f"{os.getpid()}\n")
    docker.ps_output = (
        f"fabricgym-otelcol-old\tfabricgym.otel.marker={tmp_path / 'gone'}\n"
        f"fabricgym-otelcol-live\tfabricgym.otel.marker={live_marker}\n"
    ).replace("fabricgym.otel.marker=", "")
    otel, _ = _make(tmp_path, docker=docker)
    otel.start()
    otel.abort()
    assert ("rm", "-f", "fabricgym-otelcol-old") in docker.calls
    assert ("rm", "-f", "fabricgym-otelcol-live") not in docker.calls


def _collection_in(tree: Path, run_id: str, docker: FakeDocker | None = None) -> OtelCollection:
    run_dir = tree / "runs" / "2026-10-05T00-00-00"
    run_dir.mkdir(parents=True)
    (run_dir.parent / f".in_progress.{run_dir.name}").write_text(f"{os.getpid()}\n")
    return OtelCollection(
        run_dir=run_dir,
        run_id=run_id,
        settings=OtelSettings(roll_interval_s=60, start_timeout_s=1, sync_timeout_s=2),
        docker=cast(collection.DockerCli, docker or FakeDocker()),
        host_network=True,
        http_get=lambda url, timeout=2.0: 200,
        http_post=lambda url, body, timeout=5.0: 200,
        counters=FakeCounters(),
    )


def test_same_run_id_in_different_trees_gets_different_container_names(tmp_path):
    a = _collection_in(tmp_path / "a", "2026-10-05T00-00-00")
    b = _collection_in(tmp_path / "b", "2026-10-05T00-00-00")
    assert a.container_name != b.container_name
    # Stable: the same run directory always maps to the same name.
    assert a.container_name == collection.container_name_for(
        "2026-10-05T00-00-00", (tmp_path / "a" / "runs" / ".in_progress.2026-10-05T00-00-00")
    )


@pytest.mark.parametrize("run_id", ["bert sweep", "a/b:c", "  ", "-lead", "ünïcode"])
def test_free_form_run_ids_give_docker_safe_container_names(tmp_path, run_id):
    import re

    otel = _collection_in(tmp_path, run_id)
    assert re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", otel.container_name)


def test_sweep_leaves_a_live_same_name_container_from_another_tree_alone(tmp_path):
    # A hash collision (or a hand-made name clash): the other container's marker
    # is live and not ours, so it must survive; docker run then fails loudly.
    docker = FakeDocker()
    otel = _collection_in(tmp_path / "ours", "r", docker=docker)
    other_marker = tmp_path / "other" / ".in_progress.r"
    other_marker.parent.mkdir()
    other_marker.write_text(f"{os.getpid()}\n")
    docker.ps_output = f"{otel.container_name}\t{other_marker}\n"
    otel.start()
    otel.abort()
    sweep_rms = docker.calls[: docker.calls.index(next(c for c in docker.calls if "-d" in c))]
    assert ("rm", "-f", otel.container_name) not in sweep_rms


def test_sweep_removes_our_own_leftover_container(tmp_path):
    docker = FakeDocker()
    otel = _collection_in(tmp_path, "r", docker=docker)
    ours = tmp_path / "runs" / ".in_progress.2026-10-05T00-00-00"
    docker.ps_output = f"{otel.container_name}\t{ours.resolve()}\n"
    otel.start()
    otel.abort()
    sweep_rms = docker.calls[: docker.calls.index(next(c for c in docker.calls if "-d" in c))]
    assert ("rm", "-f", otel.container_name) in sweep_rms


def test_free_ports_holds_every_socket_until_all_are_picked(monkeypatch):
    # A kernel that would hand the lowest free port back after each close.
    bound: set[int] = set()

    class FakeSocket:
        def __init__(self):
            self.port = 0

        def bind(self, addr):
            self.port = min(p for p in range(40000, 40010) if p not in bound)
            bound.add(self.port)

        def getsockname(self):
            return ("127.0.0.1", self.port)

        def close(self):
            bound.discard(self.port)

    monkeypatch.setattr(collection.socket, "socket", FakeSocket)
    ports = collection._free_ports(4)
    assert len(set(ports)) == 4
    assert not bound  # all released afterwards


def test_secrets_never_appear_on_the_command_line(tmp_path):
    from fabricgym._config.settings import OtelSinkSettings
    from fabricgym._domain.fabric.credentials import CredentialStore, PasswordCredential

    sink = OtelSinkSettings(
        name="o",
        exporter="otlphttp",
        signals=["logs"],
        preflight="127.0.0.1:1",
        env={"TOK": "c.password"},
        config={"endpoint": "http://x", "headers": {"Authorization": "Bearer ${env:TOK}"}},
    )
    docker = FakeDocker()
    run_dir = tmp_path / "r" / "x"
    run_dir.mkdir(parents=True)
    otel = OtelCollection(
        run_dir=run_dir,
        run_id="x",
        settings=OtelSettings(sinks=[sink]),
        credential_store=CredentialStore(
            {"c": PasswordCredential(username="u", password="hunter2")}
        ),
        docker=docker,
        host_network=True,
        http_get=lambda u, timeout=2.0: 200,
        http_post=lambda u, b, timeout=5.0: 200,
        counters=FakeCounters(),
    )
    otel._preflight = lambda: None  # no real TCP in a unit test
    otel.start()
    otel.abort()
    assert all("hunter2" not in " ".join(c) for c in docker.calls)
    assert any(e.get("TOK") == "hunter2" for e in docker.envs)
    assert (
        "hunter2"
        not in (run_dir / "telemetry" / "otel" / "collector" / "collector.yaml").read_text()
    )


class _FakeCollectorServer(http.server.ThreadingHTTPServer):
    """Stands in for the collector's OTLP/HTTP receiver on the run's own port."""

    def __init__(self, port: int, status: int) -> None:
        super().__init__(("127.0.0.1", port), _FakeReceiver)
        self.status = status
        self.received: list[tuple[str, str, bytes]] = []


class _FakeReceiver(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        server = cast(_FakeCollectorServer, self.server)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        server.received.append((self.path, self.headers.get("Content-Type") or "", body))
        self.send_response(server.status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - stdlib signature
        pass


@contextmanager
def _fake_collector(port: int, status: int = 200) -> Iterator[_FakeCollectorServer]:
    server = _FakeCollectorServer(port, status)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


_FIRING = SpanData(
    name="impairment.uplink",
    start_ns=1_000,
    end_ns=5_000,
    attributes={
        "impairment.kind": "clab-link",
        "impairment.deviation_ns": 480,
        "impairment.outside_window": True,
    },
    events=(SpanEvent(name="inject", time_ns=1_000, attributes={"impairment.status": "ok"}),),
)


def test_emit_spans_round_trips_through_a_fake_collector(tmp_path):
    otel, _ = _make(tmp_path, http_post=collection._http_post)  # the real urllib path
    with _fake_collector(otel.ports.otlp_http) as server:
        otel.emit_spans([_FIRING])
    [(path, content_type, body)] = server.received
    assert (path, content_type) == ("/v1/traces", "application/json")
    row = mapping.map_request("traces", json.loads(body))["otel_traces"][0]
    assert (row["SpanName"], row["Timestamp"], row["Duration"], row["ServiceName"]) == (
        "impairment.uplink",
        1_000,
        4_000,
        "fabricgym",
    )
    assert dict(row["SpanAttributes"]) == {
        "impairment.kind": "clab-link",
        "impairment.deviation_ns": "480",
        "impairment.outside_window": "true",
    }
    assert (row["Events.Name"], row["Events.Timestamp"]) == (["inject"], [1_000])
    assert row["Events.Attributes"] == [[("impairment.status", "ok")]]


def test_emit_spans_raises_on_non_2xx(tmp_path):
    otel, _ = _make(tmp_path, http_post=collection._http_post)
    with _fake_collector(otel.ports.otlp_http, status=503) as server:
        with pytest.raises(TelemetryError, match="HTTP 503"):
            otel.emit_spans([_FIRING])
    assert len(server.received) == 1


def test_emit_spans_raises_when_collector_unreachable(tmp_path):
    otel, _ = _make(tmp_path, http_post=collection._http_post)  # nothing listens on the port
    with pytest.raises(TelemetryError, match="unreachable"):
        otel.emit_spans([_FIRING])


def test_emit_spans_with_no_spans_is_a_no_op(tmp_path):
    otel, _ = _make(tmp_path, http_post=collection._http_post)
    with _fake_collector(otel.ports.otlp_http) as server:
        otel.emit_spans([])
    assert server.received == []


# -- abort / stop never leak a container (R3) --------------------------------


class RaisingDocker(FakeDocker):
    """Every docker call raises the next exception in ``errors`` (then the last one)."""

    def __init__(self, errors):
        super().__init__()
        self.errors = list(errors)

    def run(self, *args, check=False, timeout=60, env=None):
        self.calls.append(args)
        raise self.errors.pop(0) if len(self.errors) > 1 else self.errors[0]


@pytest.mark.parametrize(
    "error",
    [FileNotFoundError("docker"), subprocess.TimeoutExpired(["docker"], 60)],
    ids=["no-docker", "timeout"],
)
def test_abort_never_raises_when_docker_fails(tmp_path, error):
    docker = FakeDocker()
    otel, _ = _make(tmp_path, docker=docker)
    otel.start()
    broken = RaisingDocker([error])
    otel._docker = broken
    otel.abort()  # must not raise
    assert ("rm", "-f", otel.container_name) in broken.calls
    otel.abort()  # idempotent: no further docker calls
    assert broken.calls.count(("rm", "-f", otel.container_name)) == 1


def test_abort_before_start_never_raises_without_docker(tmp_path):
    otel, _ = _make(tmp_path, docker=RaisingDocker([FileNotFoundError("docker")]))
    otel.abort()


def test_stop_removes_container_even_when_docker_stop_times_out(tmp_path):
    class StopTimesOut(FakeDocker):
        def run(self, *args, check=False, timeout=60, env=None):
            if args[0] in ("stop", "logs"):
                self.calls.append(args)
                raise subprocess.TimeoutExpired(["docker", *args], timeout)
            return super().run(*args, check=check, timeout=timeout, env=env)

    docker = StopTimesOut()
    otel, _ = _make(tmp_path, docker=docker)
    otel.start()
    report = otel.stop()
    assert ("rm", "-f", otel.container_name) in docker.calls
    assert any("did not stop cleanly" in w for w in report.warnings)
    with pytest.raises(RuntimeError, match="already stopped"):
        otel.stop()


def test_stop_removes_container_when_tailer_stop_raises_unexpectedly(tmp_path):
    docker = FakeDocker()
    otel, _ = _make(tmp_path, docker=docker)
    otel.start()
    tailer = otel._tailer
    assert tailer is not None
    real_stop = tailer.stop

    def boom(raise_errors=True):
        real_stop(raise_errors=False)
        raise KeyError("boom")

    tailer.stop = boom  # type: ignore[method-assign]
    with pytest.raises(KeyError):
        otel.stop()
    assert ("rm", "-f", otel.container_name) in docker.calls
    otel.abort()  # already finished: no second rm
    assert docker.verbs().count("rm") == 1


# -- stale-container sweep reuses the run-scope liveness rule (R6) ------------


def test_sweep_keeps_container_whose_marker_is_empty(tmp_path):
    docker = FakeDocker()
    empty_marker = tmp_path / "empty"
    empty_marker.write_text("")
    docker.ps_output = f"fabricgym-otelcol-empty\t{empty_marker}\n"
    otel, _ = _make(tmp_path, docker=docker)
    otel.start()
    otel.abort()
    assert ("rm", "-f", "fabricgym-otelcol-empty") not in docker.calls


def test_sweep_removes_container_whose_owner_died(tmp_path):
    docker = FakeDocker()
    dead_marker = tmp_path / "dead"
    dead_marker.write_text("999999999\n")  # above any real pid_max
    docker.ps_output = f"fabricgym-otelcol-dead\t{dead_marker}\n"
    otel, _ = _make(tmp_path, docker=docker)
    otel.start()
    otel.abort()
    assert ("rm", "-f", "fabricgym-otelcol-dead") in docker.calls


# -- a marker the sweep cannot read (another user's run) -----------------------
# Another user's marker can sit where this user cannot stat or read it. Python
# versions disagree on what the existence check then does: older ones raise
# PermissionError, newer ones answer False. Each case below forces one answer
# for the marker path only, so the tests hold on any interpreter.


def _unreadable(marker: Path, behaviour: str, monkeypatch: pytest.MonkeyPatch) -> None:
    target = str(marker)
    if behaviour == "os.stat raises":
        real_stat = os.stat

        def stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
            if os.fspath(path) == target:
                raise PermissionError(13, "Permission denied", target)
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(os, "stat", stat)
        return
    real_exists = Path.exists

    def exists(self: Path, *args: Any, **kwargs: Any) -> bool:
        if str(self) == target:
            if behaviour == "Path.exists raises":
                raise PermissionError(13, "Permission denied", target)
            return False  # newer Pythons: the permission error reads as "missing"
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", exists)


@pytest.mark.parametrize(
    "behaviour", ["os.stat raises", "Path.exists raises", "Path.exists says False"]
)
def test_sweep_keeps_container_whose_marker_cannot_be_checked(tmp_path, monkeypatch, behaviour):
    docker = FakeDocker()
    marker = tmp_path / "other-user" / ".in_progress.r"
    marker.parent.mkdir()
    marker.write_text(f"{os.getpid()}\n")  # a live owner, hidden from this user
    docker.ps_output = f"fabricgym-otelcol-other\t{marker}\n"
    otel, _ = _make(tmp_path, docker=docker)
    _unreadable(marker, behaviour, monkeypatch)
    otel.start()
    otel.abort()
    assert ("rm", "-f", "fabricgym-otelcol-other") not in docker.calls


def test_sweep_keeps_container_whose_marker_exists_but_cannot_be_read(tmp_path, monkeypatch):
    docker = FakeDocker()
    marker = tmp_path / ".in_progress.r"
    marker.write_text("999999999\n")  # would read as dead, if it could be read
    docker.ps_output = f"fabricgym-otelcol-other\t{marker}\n"
    otel, _ = _make(tmp_path, docker=docker)
    real_read_text: Callable[..., str] = Path.read_text

    def read_text(self: Path, encoding: str | None = None, errors: str | None = None) -> str:
        if self == marker:
            raise PermissionError(13, "Permission denied", str(marker))
        return real_read_text(self, encoding=encoding, errors=errors)

    monkeypatch.setattr(Path, "read_text", read_text)
    otel.start()
    otel.abort()
    assert ("rm", "-f", "fabricgym-otelcol-other") not in docker.calls


# -- counters that are not collector counters (counters.py ValueError) --------


def test_unparseable_counters_are_telemetry_error_with_log_tail(tmp_path):
    def garbage(url, timeout=5.0):
        return parse_counters("<html>not prometheus</html>\n")

    docker = FakeDocker()
    otel, _ = _make(tmp_path, docker=docker, counters=garbage)
    otel.start()
    with pytest.raises(TelemetryError, match="(?s)unexpected metrics.*collector log line"):
        otel.stop()
    assert ("rm", "-f", otel.container_name) in docker.calls


# -- each durable-loss check (R12) ---------------------------------------------


def _loss_case(tmp_path, *, accepted, spooled, spool_points):
    """A started collection whose sync passes, so stop()'s own checks decide."""
    counters = FakeCounters()
    docker = FakeDocker()
    otel, run_dir = _make(tmp_path, docker=docker, counters=counters)
    otel.start()
    otel.sync = lambda timeout=None: None  # type: ignore[method-assign]
    if spool_points:
        (run_dir / "telemetry" / "otel" / "spool" / "metrics.jsonl").write_text(
            _gauge_line(spool_points)
        )
    counters.accepted["metrics"] = accepted
    counters.spooled["metrics"] = spooled
    return otel, run_dir, docker


def test_accepted_but_not_spooled_is_loss(tmp_path):
    otel, _, docker = _loss_case(tmp_path, accepted=3, spooled=2, spool_points=2)
    with pytest.raises(OtelLossError, match="metrics: accepted 3 but spooled 2"):
        otel.stop()
    assert ("rm", "-f", otel.container_name) in docker.calls


def test_spooled_but_not_decoded_is_loss(tmp_path):
    otel, _, _ = _loss_case(tmp_path, accepted=3, spooled=3, spool_points=2)
    with pytest.raises(OtelLossError, match="metrics: spooled 3 but decoded 2"):
        otel.stop()


def test_decoded_but_not_written_is_loss(tmp_path):
    otel, _, _ = _loss_case(tmp_path, accepted=2, spooled=2, spool_points=2)
    tailer = otel._tailer
    assert tailer is not None
    tailer.rows_written = lambda: dict.fromkeys(  # type: ignore[method-assign]
        collection.SIGNAL_TABLES["metrics"] + ("otel_logs", "otel_traces"), 0
    )
    with pytest.raises(OtelLossError, match="metrics: decoded 2 items but wrote 0 rows"):
        otel.stop()


def test_compaction_failure_is_loss_and_keeps_parts_and_spool(tmp_path, monkeypatch):
    otel, run_dir, _ = _loss_case(tmp_path, accepted=2, spooled=2, spool_points=2)

    def disk_full(otel_dir):
        raise OSError("disk full")

    monkeypatch.setattr(collection, "compact_all", disk_full)
    with pytest.raises(OtelLossError, match="compaction failed: disk full"):
        otel.stop()
    otel_dir = run_dir / "telemetry" / "otel"
    assert list((otel_dir / "parts" / "otel_metrics_gauge").glob("part-*.parquet"))
    assert (otel_dir / "spool" / "metrics.jsonl").exists()
    assert not (otel_dir / "spool" / "metrics.jsonl.zst").exists()


# -- manifest block (R16) --------------------------------------------------------


def test_manifest_carries_collector_version_and_per_sink_warnings(tmp_path):
    from fabricgym._config.settings import OtelSinkSettings

    sink = OtelSinkSettings(
        name="o",
        exporter="otlphttp",
        signals=["logs"],
        preflight="127.0.0.1:1",
        config={"endpoint": "http://x"},
    )
    counters = FakeCounters()
    otel, _ = _make(
        tmp_path,
        counters=counters,
        settings=OtelSettings(
            sinks=[sink], start_timeout_s=1, sync_timeout_s=2, sink_drain_timeout_s=0
        ),
    )
    otel._preflight = lambda: None  # type: ignore[method-assign]
    otel.start()
    counters.extra = 'otelcol_exporter_send_failed_log_records{exporter="otlphttp/o"} 2\n'
    report = otel.stop()
    block = report.manifest_block
    assert block["collector_version"] == "0.162.0"
    assert block["collector_image"].endswith(":" + block["collector_version"])
    expected = "OTLP sink 'o' failed to deliver 2 logs items"
    assert block["sinks"]["o"]["warnings"] == [expected]
    assert block["sinks"]["o"]["signals"] == {"logs": {"sent": 0, "failed": 2}}
    assert report.warnings == (expected,)


def test_marker_label_is_absolute_for_a_relative_run_dir(tmp_path, monkeypatch):
    # Another fabricgym process sweeping from a different cwd must resolve the
    # label to this run's marker, or it would remove a live run's collector.
    monkeypatch.chdir(tmp_path)
    run_dir = Path("runs") / "rel"
    run_dir.mkdir(parents=True)
    docker = FakeDocker()
    otel = OtelCollection(
        run_dir=run_dir,
        run_id="rel",
        settings=OtelSettings(start_timeout_s=1),
        docker=docker,
        host_network=True,
        http_get=lambda url, timeout=2.0: 200,
        http_post=lambda url, body, timeout=5.0: 200,
        counters=FakeCounters(),
    )
    otel.start()
    otel.abort()
    run = next(c for c in docker.calls if c[0] == "run" and "-d" in c)
    label = next(a for a in run if a.startswith("fabricgym.otel.marker="))
    marker = Path(label.partition("=")[2])
    assert marker.is_absolute()
    assert marker == tmp_path.resolve() / "runs" / ".in_progress.rel"


def test_docker_cli_tolerates_non_utf8_output(monkeypatch):
    real_run = subprocess.run

    def as_shell(argv, **kwargs):  # same kwargs, a command that prints a non-UTF-8 byte
        return real_run(["sh", "-c", "printf 'log \\377 line'"], **kwargs)

    monkeypatch.setattr(collection.subprocess, "run", as_shell)
    result = collection.DockerCli().run("logs", "x")
    assert result.stdout == "log � line"


# -- sink drain --------------------------------------------------------------------


def _drain_case(tmp_path, *, sink_sent):
    """10 spooled points in one metric. Like the pinned image, the otlp_json_file
    receiver reports 1 (it counts metrics); the sink exporter counts points."""
    from fabricgym._config.settings import OtelSinkSettings

    sink = OtelSinkSettings(
        name="o",
        exporter="otlphttp",
        signals=["metrics"],
        preflight="127.0.0.1:1",
        config={"endpoint": "http://x"},
    )
    counters = FakeCounters()
    otel, run_dir = _make(
        tmp_path,
        counters=counters,
        settings=OtelSettings(
            sinks=[sink], start_timeout_s=1, sync_timeout_s=2, sink_drain_timeout_s=0
        ),
    )
    otel._preflight = lambda: None  # type: ignore[method-assign]
    otel.start()
    (run_dir / "telemetry" / "otel" / "spool" / "metrics.jsonl").write_text(_gauge_line(10))
    counters.accepted["metrics"] = 10
    counters.extra = (
        'otelcol_receiver_accepted_metric_points{receiver="otlp_json_file/metrics"} 1\n'
        f'otelcol_exporter_sent_metric_points{{exporter="otlphttp/o"}} {sink_sent}\n'
    )
    return otel


def test_sink_drain_compares_exporter_points_not_receiver_metric_count(tmp_path):
    report = _drain_case(tmp_path, sink_sent=10).stop()
    assert report.warnings == ()


def test_sink_drain_shortfall_is_a_warning_in_points(tmp_path):
    report = _drain_case(tmp_path, sink_sent=4).stop()
    expected = "OTLP sink drain incomplete at stop: metrics: sink 'o' handled 4 of 10 spooled items"
    assert report.warnings == (expected,)
    assert report.manifest_block["sinks"]["o"]["warnings"] == [expected]
