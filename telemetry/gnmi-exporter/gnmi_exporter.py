#!/usr/bin/env python3
"""
gnmi_exporter — polls gNMI targets via Get RPC and exposes Prometheus metrics.

Used for switches that don't support gNMI Subscribe (e.g. sonic-vs).
For switches that support Subscribe, use gnmic directly in subscribe mode.

Periodically runs `gnmic get` against each target, parses the OpenConfig
interface counter JSON, and serves Prometheus-formatted metrics.

Environment variables:
  GNMI_CONFIG     Path to YAML config file (default: /app/gnmi_exporter.yaml)
  PORT            Listen port (default: 9116)
  POLL_INTERVAL   Seconds between polls (default: 5)
"""

import json
import os
import subprocess
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import yaml

CONFIG_PATH = os.environ.get("GNMI_CONFIG", "/app/gnmi_exporter.yaml")
PORT = int(os.environ.get("PORT", "9116"))
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL", "5"))

COUNTER_FIELDS = [
    "in-octets",
    "out-octets",
    "in-pkts",
    "out-pkts",
    "in-unicast-pkts",
    "out-unicast-pkts",
    "in-broadcast-pkts",
    "out-broadcast-pkts",
    "in-multicast-pkts",
    "out-multicast-pkts",
    "in-discards",
    "out-discards",
    "in-errors",
    "out-errors",
]

_cache = {"payload": "", "timestamp": 0.0}
_config = {"targets": {}}


def _load_config():
    global _config
    try:
        with open(CONFIG_PATH) as f:
            _config = yaml.safe_load(f) or {"targets": {}}
    except Exception as e:
        print(f"Failed to load config {CONFIG_PATH}: {e}")
        _config = {"targets": {}}


def _gnmic_get(address, username, password, target=None):
    """Run gnmic get for all interfaces. Returns parsed JSON or None.

    If ``target`` is set, passes ``--target <target>`` so the gNMI prefix
    selects the right data tree. Physical SONiC requires this (typically
    ``OC-YANG``) — without it the server returns
    ``Unimplemented: No target specified in prefix``.
    """
    cmd = [
        "gnmic",
        "get",
        "-a",
        address,
        "--insecure",
        "-u",
        username,
        "-p",
        password,
        "--timeout",
        "3s",
    ]
    if target:
        cmd += ["--target", target]
    cmd += [
        "--path",
        "/openconfig-interfaces:interfaces",
        "-e",
        "json_ietf",
        "--format",
        "json",
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        if result.returncode != 0:
            return None
        return json.loads(result.stdout)
    except Exception:
        return None


def _parse_counters(gnmic_output, target_label):
    """Parse gnmic get JSON output into Prometheus lines."""
    lines = []
    if not gnmic_output:
        return lines

    for entry in gnmic_output:
        updates = entry.get("updates", [])
        for update in updates:
            values = update.get("values", {})
            # Navigate to the interface list
            iface_list = _extract_interface_list(values)
            for iface in iface_list:
                state = iface.get("state", {})
                name = state.get("name", "")
                if not name:
                    continue
                counters = state.get("counters", {})
                if not counters:
                    continue
                for field in COUNTER_FIELDS:
                    val = counters.get(field)
                    if val is not None:
                        metric_name = f"gnmi_interface_{field.replace('-', '_')}"
                        labels = f'target="{target_label}",interface="{name}"'
                        lines.append(f"{metric_name}{{{labels}}} {val}")
    return lines


def _extract_interface_list(values):
    """Extract the interface list from nested gNMI response values."""
    for _k, v in values.items():
        if not isinstance(v, dict):
            continue
        for _k2, v2 in v.items():
            if not isinstance(v2, dict):
                continue
            iface_list = v2.get("interface", [])
            if isinstance(iface_list, list):
                return iface_list
    return []


def _build_metrics():
    """Poll all targets and build Prometheus metrics payload."""
    now = time.time()
    if now - _cache["timestamp"] < POLL_INTERVAL and _cache["payload"]:
        return _cache["payload"]

    lines = []
    targets = _config.get("targets", {})

    for address, target_cfg in targets.items():
        username = target_cfg.get("username", "admin")
        password = target_cfg.get("password", "admin")
        gnmi_target = target_cfg.get("target")

        data = _gnmic_get(address, username, password, target=gnmi_target)
        if data:
            # Use configured name if available, else fall back to IP
            target_label = target_cfg.get("name") or address.split(":")[0]
            target_lines = _parse_counters(data, target_label)
            lines.extend(target_lines)

    # Add help/type headers
    header_lines = []
    seen_metrics = set()
    for line in lines:
        metric_name = line.split("{")[0]
        if metric_name not in seen_metrics:
            seen_metrics.add(metric_name)
            header_lines.append(f"# TYPE {metric_name} gauge")

    if not header_lines:
        payload = "# No gNMI data available\n"
    else:
        payload = "\n".join(header_lines + lines) + "\n"

    _cache["payload"] = payload
    _cache["timestamp"] = now
    return payload


class ReuseAddrHTTPServer(HTTPServer):
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/metrics":
            self.send_response(404)
            self.end_headers()
            return
        body = _build_metrics().encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass  # Suppress per-request logging


if __name__ == "__main__":
    _load_config()
    targets = _config.get("targets", {})
    print(
        f"gnmi_exporter listening on :{PORT}, polling {len(targets)} target(s) every {POLL_INTERVAL}s"
    )
    for addr in targets:
        print(f"  target: {addr}")
    srv = ReuseAddrHTTPServer(("0.0.0.0", PORT), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
