"""Serve containerlab nodes' kernel interface counters as Prometheus metrics.

Runs with ``--pid host``: each node's container ID is found in
``/proc/<pid>/cgroup`` and its counters are read from ``/proc/<pid>/net/dev``.
Only the configured fabric ports are exported. Standard library only.

Config, from the ``NETDEV_CONFIG`` environment variable (JSON)::

    {"targets": [{"node": "leaf1", "container_id": "<64 hex>",
                  "ports": {"eth1": "Ethernet0"}}]}
"""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
import traceback
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

POLL_INTERVAL_SECONDS = 1.0
DEFAULT_PORT = 9117

# (metric name, key in the parsed sample), in render order.
_METRICS: tuple[tuple[str, str], ...] = (
    ("fabricgym_iface_in_octets", "rx_bytes"),
    ("fabricgym_iface_out_octets", "tx_bytes"),
    ("fabricgym_iface_in_errors", "rx_errs"),
    ("fabricgym_iface_out_errors", "tx_errs"),
    ("fabricgym_iface_in_discards", "rx_drop"),
    ("fabricgym_iface_out_discards", "tx_drop"),
    ("fabricgym_iface_in_multicast_pkts", "rx_multicast"),
)

# Column positions in a /proc/net/dev line after the "name:" prefix.
_COLUMNS: dict[str, int] = {
    "rx_bytes": 0,
    "rx_errs": 2,
    "rx_drop": 3,
    "rx_multicast": 7,
    "tx_bytes": 8,
    "tx_errs": 10,
    "tx_drop": 11,
}
_COLUMN_COUNT = 16


@dataclass(frozen=True)
class Target:
    node: str
    container_id: str
    ports: Mapping[str, str]  # container interface -> NOS port name


def parse_net_dev(text: str) -> dict[str, dict[str, int]]:
    """Parse ``/proc/net/dev`` into ``{interface: {field: value}}``."""
    parsed: dict[str, dict[str, int]] = {}
    for line in text.splitlines():
        name, sep, rest = line.partition(":")
        if not sep:
            continue  # the two header lines have no colon-terminated name
        fields = rest.split()
        if len(fields) < _COLUMN_COUNT:
            continue
        parsed[name.strip()] = {key: int(fields[col]) for key, col in _COLUMNS.items()}
    return parsed


def find_pid(container_id: str, proc_root: Path) -> int | None:
    """Return the lowest PID whose cgroup mentions the full container ID."""
    pids = sorted(int(entry.name) for entry in proc_root.iterdir() if entry.name.isdigit())
    for pid in pids:
        try:
            cgroup = (proc_root / str(pid) / "cgroup").read_text()
        except OSError:
            continue  # the process exited mid-scan
        if container_id in cgroup:
            return pid
    return None


def render_metrics(
    samples: Mapping[str, Mapping[str, dict[str, int]]],
    up: Mapping[str, bool],
) -> str:
    """Render Prometheus text format; ``samples[node][nos_port]``."""
    lines: list[str] = []
    for metric, key in _METRICS:
        lines.append(f"# TYPE {metric} counter")
        for node, ports in samples.items():
            for port, counters in ports.items():
                lines.append(
                    f'{metric}{{node="{_escape(node)}",interface="{_escape(port)}"}} {counters[key]}'
                )
    lines.append("# TYPE fabricgym_netdev_target_up gauge")
    for node, is_up in up.items():
        lines.append(f'fabricgym_netdev_target_up{{node="{_escape(node)}"}} {int(is_up)}')
    return "\n".join(lines) + "\n"


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def load_targets(raw: str) -> list[Target]:
    config = json.loads(raw)
    return [
        Target(node=t["node"], container_id=t["container_id"], ports=dict(t["ports"]))
        for t in config["targets"]
    ]


class Reader:
    """Polls every target and holds the latest rendered metrics."""

    def __init__(self, targets: Sequence[Target], proc_root: Path = Path("/proc")) -> None:
        self._targets = list(targets)
        self._proc = proc_root
        self._pids: dict[str, int | None] = {t.node: None for t in self._targets}
        self._lock = threading.Lock()
        self._text = render_metrics({}, {t.node: False for t in self._targets})

    def poll_once(self) -> None:
        samples: dict[str, dict[str, dict[str, int]]] = {}
        up: dict[str, bool] = {}
        for target in self._targets:
            counters = self._read(target)
            up[target.node] = counters is not None
            if counters is not None:
                samples[target.node] = counters
        text = render_metrics(samples, up)
        with self._lock:
            self._text = text

    def render(self) -> str:
        with self._lock:
            return self._text

    def _read(self, target: Target) -> dict[str, dict[str, int]] | None:
        for _attempt in range(2):  # a stale PID gets one rescan in the same poll
            pid = self._pids[target.node]
            if pid is None:
                pid = find_pid(target.container_id, self._proc)
                self._pids[target.node] = pid
                if pid is None:
                    return None
            try:
                parsed = parse_net_dev((self._proc / str(pid) / "net" / "dev").read_text())
            except OSError:
                self._pids[target.node] = None
                continue
            return {nos: parsed[iface] for iface, nos in target.ports.items() if iface in parsed}
        return None


def make_server(reader: Reader, host: str, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path.split("?")[0] != "/metrics":
                self.send_error(404)
                return
            body = reader.render().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    return ThreadingHTTPServer((host, port), Handler)


def poll_loop(reader: Reader, stop: threading.Event) -> int:
    """Poll until told to stop (0). An unexpected error ends it (1), loudly.

    Expected per-target conditions are handled inside the reader. Anything
    else must not leave a server answering with frozen counters, so the
    caller exits non-zero and the container dies.
    """
    while not stop.is_set():
        try:
            reader.poll_once()
        except Exception:
            traceback.print_exc()
            return 1
        stop.wait(POLL_INTERVAL_SECONDS)
    return 0


def main() -> int:
    raw = os.environ.get("NETDEV_CONFIG")
    if not raw:
        print("NETDEV_CONFIG is not set", file=sys.stderr)
        return 2
    reader = Reader(load_targets(raw))
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda _signum, _frame: stop.set())
    reader.poll_once()
    server = make_server(reader, "0.0.0.0", int(os.environ.get("NETDEV_PORT", DEFAULT_PORT)))  # noqa: S104
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        return poll_loop(reader, stop)
    except KeyboardInterrupt:
        return 0
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
