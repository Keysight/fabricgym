"""Docker fixtures: a throwaway ClickHouse and helpers to drive OtelCollection."""

from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from fabricgym._config.settings import OtelSettings, OtelSinkSettings
from fabricgym._infrastructure.telemetry.otel import OtelCollection
from fabricgym._infrastructure.telemetry.otel.schema import render_ddl

CLICKHOUSE_IMAGE = "clickhouse/clickhouse-server:25.8"


def _docker_usable() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _docker_usable(), reason="Docker is not usable"),
]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@dataclass
class ClickHouse:
    name: str
    http_port: int
    native_port: int

    @property
    def http_url(self) -> str:
        return f"http://127.0.0.1:{self.http_port}"

    @property
    def native_from_host(self) -> str:
        return f"127.0.0.1:{self.native_port}"

    @property
    def native_from_collector(self) -> str:
        host = "127.0.0.1" if sys.platform.startswith("linux") else "host.docker.internal"
        return f"{host}:{self.native_port}"

    def query(self, sql: str) -> bytes:
        request = urllib.request.Request(self.http_url, data=sql.encode())
        with urllib.request.urlopen(request, timeout=30) as r:  # noqa: S310 - localhost
            return bytes(r.read())

    def apply_ddl(self, database: str, ddl: str | None = None) -> None:
        self.query(f"DROP DATABASE IF EXISTS {database}")
        self.query(f"CREATE DATABASE {database}")
        text = ddl if ddl is not None else render_ddl(database)
        for statement in text.split(";"):
            body = "\n".join(
                line for line in statement.splitlines() if not line.startswith("--")
            ).strip()
            if body:
                self.query(body)

    def select_arrow(self, sql: str) -> pa.Table:
        return pq.read_table(io.BytesIO(self.query(sql + " FORMAT Parquet")))

    def stop_container(self) -> None:
        subprocess.run(["docker", "stop", self.name], capture_output=True, check=True, timeout=60)

    def start_container(self) -> None:
        subprocess.run(["docker", "start", self.name], capture_output=True, check=True, timeout=60)
        _wait_http(self.http_url)


def _wait_http(url: str, timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url + "/ping", timeout=2) as r:  # noqa: S310
                r.read()
            return
        except OSError:
            time.sleep(0.5)
    raise RuntimeError(f"ClickHouse at {url} did not come up")


@pytest.fixture(scope="module")
def clickhouse() -> Iterator[ClickHouse]:
    ch = ClickHouse(f"fabricgym-test-ch-{uuid.uuid4().hex[:8]}", _free_port(), _free_port())
    subprocess.run(
        [
            "docker", "run", "-d", "--name", ch.name, "-e", "CLICKHOUSE_SKIP_USER_SETUP=1",
            "-p", f"127.0.0.1:{ch.http_port}:8123", "-p", f"127.0.0.1:{ch.native_port}:9000",
            CLICKHOUSE_IMAGE,
        ],
        capture_output=True, check=True, timeout=300,
    )  # fmt: skip
    try:
        _wait_http(ch.http_url)
        yield ch
    finally:
        subprocess.run(["docker", "rm", "-f", ch.name], capture_output=True, timeout=60)


def ch_sink(ch: ClickHouse, database: str, **config: Any) -> OtelSinkSettings:
    return OtelSinkSettings(
        name="ch",
        exporter="clickhouse",
        signals=["metrics", "logs", "traces"],
        preflight=ch.native_from_host,
        schema_check=ch.http_url,
        config={
            "endpoint": f"tcp://{ch.native_from_collector}",
            "database": database,
            "create_schema": False,
            **config,
        },
    )


def new_run_dir(tmp_path: Path) -> Path:
    run_dir = tmp_path / "runs" / time.strftime("%Y-%m-%dT%H-%M-%S")
    run_dir.mkdir(parents=True)
    (run_dir.parent / f".in_progress.{run_dir.name}").write_text(f"{os.getpid()}\n")
    return run_dir


def start_collection(
    run_dir: Path, sinks: Sequence[OtelSinkSettings] = (), **settings: Any
) -> OtelCollection:
    otel = OtelCollection(
        run_dir=run_dir, run_id=run_dir.name, settings=OtelSettings(sinks=list(sinks), **settings)
    )
    otel.start()
    return otel


def _body(request: dict[str, Any]) -> bytes:
    return json.dumps(request, allow_nan=False).encode()


def post(endpoint: str, signal: str, request: dict[str, Any]) -> int:
    req = urllib.request.Request(
        f"{endpoint}/v1/{signal}", data=_body(request), headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 - localhost
        return int(r.status)


def post_retrying(
    endpoint: str, signal: str, request: dict[str, Any], attempts: int = 5, backoff_s: float = 0.5
) -> tuple[int, int]:
    """POST like a workload's OTLP forwarder: retry on any non-2xx or transport error.

    Returns (final status, attempts used). A collector that ever answers non-2xx
    to a request it already spooled shows up as duplicate rows."""
    status = 0
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(
            f"{endpoint}/v1/{signal}",
            data=_body(request),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 - localhost
                status = int(r.status)
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
        except OSError:
            status = 0
        if 200 <= status < 300:
            return status, attempt
        time.sleep(backoff_s)
    return status, attempts
