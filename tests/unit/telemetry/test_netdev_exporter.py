"""The netdev reader is a standalone stdlib script; import it by path."""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = (
    Path(__file__).resolve().parents[3] / "telemetry" / "netdev-exporter" / "netdev_exporter.py"
)

# Kernel header and column layout captured from a container on 2026-11-30;
# the eth1 line carries the counters the expectations design quotes.
NET_DEV = """\
Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo:       0       0    0    0    0     0          0         0        0       0    0    0    0     0       0          0
 tunl0:       0       0    0    0    0     0          0         0        0       0    0    0    0     0       0          0
  eth0:     152       2    0    0    0     0          0         0       42       1    0    0    0     0       0          0
  eth1: 56267349953 41230917    3    5    0     0          0      7001 98765432101 52000111    4    6    0     0       0          0
"""

CID = "a" * 64


@pytest.fixture(scope="module")
def exporter() -> ModuleType:
    spec = importlib.util.spec_from_file_location("netdev_exporter", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["netdev_exporter"] = module
    spec.loader.exec_module(module)
    return module


def test_parse_net_dev_reads_real_header(exporter: ModuleType) -> None:
    parsed = exporter.parse_net_dev(NET_DEV)
    assert set(parsed) == {"lo", "tunl0", "eth0", "eth1"}
    assert parsed["eth1"] == {
        "rx_bytes": 56267349953,
        "rx_errs": 3,
        "rx_drop": 5,
        "rx_multicast": 7001,
        "tx_bytes": 98765432101,
        "tx_errs": 4,
        "tx_drop": 6,
    }


def test_render_uses_nos_names_and_exact_metric_names(exporter: ModuleType) -> None:
    samples = {"leaf1": {"Ethernet0": exporter.parse_net_dev(NET_DEV)["eth1"]}}
    text = exporter.render_metrics(samples, {"leaf1": True})
    assert 'fabricgym_iface_in_octets{node="leaf1",interface="Ethernet0"} 56267349953' in text
    assert 'fabricgym_iface_out_octets{node="leaf1",interface="Ethernet0"} 98765432101' in text
    assert 'fabricgym_iface_in_errors{node="leaf1",interface="Ethernet0"} 3' in text
    assert 'fabricgym_iface_out_errors{node="leaf1",interface="Ethernet0"} 4' in text
    assert 'fabricgym_iface_in_discards{node="leaf1",interface="Ethernet0"} 5' in text
    assert 'fabricgym_iface_out_discards{node="leaf1",interface="Ethernet0"} 6' in text
    assert 'fabricgym_iface_in_multicast_pkts{node="leaf1",interface="Ethernet0"} 7001' in text
    assert "# TYPE fabricgym_iface_in_octets counter" in text
    assert "# TYPE fabricgym_netdev_target_up gauge" in text
    assert 'fabricgym_netdev_target_up{node="leaf1"} 1' in text


def test_unlisted_interfaces_are_not_emitted(exporter: ModuleType, tmp_path: Path) -> None:
    proc = _fake_proc(tmp_path, 10, CID, NET_DEV)
    target = exporter.Target(node="leaf1", container_id=CID, ports={"eth1": "Ethernet0"})
    reader = exporter.Reader([target], proc)
    reader.poll_once()
    text = reader.render()
    for hidden in ('"eth0"', '"lo"', '"tunl0"', "eth0", "tunl0"):
        assert hidden not in text
    assert 'interface="Ethernet0"' in text


def test_no_unicast_or_broadcast_metrics(exporter: ModuleType) -> None:
    samples = {"leaf1": {"Ethernet0": exporter.parse_net_dev(NET_DEV)["eth1"]}}
    text = exporter.render_metrics(samples, {"leaf1": True})
    names = {line.split("{")[0] for line in text.splitlines() if line and not line.startswith("#")}
    assert names == {
        "fabricgym_iface_in_octets",
        "fabricgym_iface_out_octets",
        "fabricgym_iface_in_errors",
        "fabricgym_iface_out_errors",
        "fabricgym_iface_in_discards",
        "fabricgym_iface_out_discards",
        "fabricgym_iface_in_multicast_pkts",
        "fabricgym_netdev_target_up",
    }
    assert "unicast" not in text
    assert "broadcast" not in text


def _fake_proc(root: Path, pid: int, container_id: str, net_dev: str) -> Path:
    pid_dir = root / str(pid)
    (pid_dir / "net").mkdir(parents=True)
    (pid_dir / "cgroup").write_text(f"0::/system.slice/docker-{container_id}.scope\n")
    (pid_dir / "net" / "dev").write_text(net_dev)
    return root


def test_find_pid_picks_lowest_matching_pid(exporter: ModuleType, tmp_path: Path) -> None:
    _fake_proc(tmp_path, 300, CID, NET_DEV)
    _fake_proc(tmp_path, 120, CID, NET_DEV)
    _fake_proc(tmp_path, 50, "b" * 64, NET_DEV)
    (tmp_path / "self").mkdir()  # non-numeric entries are ignored
    assert exporter.find_pid(CID, tmp_path) == 120
    assert exporter.find_pid("c" * 64, tmp_path) is None


def test_reader_rescans_when_pid_disappears(exporter: ModuleType, tmp_path: Path) -> None:
    import shutil

    proc = _fake_proc(tmp_path, 10, CID, NET_DEV)
    target = exporter.Target(node="leaf1", container_id=CID, ports={"eth1": "Ethernet0"})
    reader = exporter.Reader([target], proc)

    reader.poll_once()
    assert 'fabricgym_netdev_target_up{node="leaf1"} 1' in reader.render()

    shutil.rmtree(proc / "10")
    reader.poll_once()
    gone = reader.render()
    assert 'fabricgym_netdev_target_up{node="leaf1"} 0' in gone
    assert "fabricgym_iface_in_octets{" not in gone

    _fake_proc(tmp_path, 77, CID, NET_DEV)
    reader.poll_once()
    back = reader.render()
    assert 'fabricgym_netdev_target_up{node="leaf1"} 1' in back
    assert 'fabricgym_iface_in_octets{node="leaf1",interface="Ethernet0"} 56267349953' in back


def test_load_targets_from_env_json(exporter: ModuleType) -> None:
    raw = json.dumps(
        {"targets": [{"node": "n", "container_id": CID, "ports": {"eth1": "Ethernet0"}}]}
    )
    targets = exporter.load_targets(raw)
    assert targets == [exporter.Target(node="n", container_id=CID, ports={"eth1": "Ethernet0"})]


def test_http_serves_metrics(exporter: ModuleType, tmp_path: Path) -> None:
    import urllib.request

    proc = _fake_proc(tmp_path, 10, CID, NET_DEV)
    reader = exporter.Reader([exporter.Target("leaf1", CID, {"eth1": "Ethernet0"})], proc)
    reader.poll_once()
    server = exporter.make_server(reader, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=5) as resp:  # noqa: S310
            body = resp.read().decode()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert 'fabricgym_iface_in_octets{node="leaf1",interface="Ethernet0"} 56267349953' in body


def test_unexpected_poll_error_ends_the_loop_nonzero(
    exporter: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A malformed net/dev is not an expected per-target condition.
    proc = _fake_proc(tmp_path, 10, CID, NET_DEV)
    (proc / "10" / "net" / "dev").write_text("  eth1: x 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15\n")
    reader = exporter.Reader([exporter.Target("leaf1", CID, {"eth1": "Ethernet0"})], proc)
    assert exporter.poll_loop(reader, threading.Event()) == 1
    assert "ValueError" in capsys.readouterr().err


def test_poll_loop_returns_zero_when_stopped(exporter: ModuleType, tmp_path: Path) -> None:
    reader = exporter.Reader([], tmp_path)
    stop = threading.Event()
    stop.set()
    assert exporter.poll_loop(reader, stop) == 0
