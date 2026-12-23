# tests/unit/infrastructure/telemetry/otel/test_tailer.py
"""SpoolTailer: spool lines -> parts + live subscriptions."""

import json
import time
from pathlib import Path
from typing import Any

import pytest

from fabricgym._application.exceptions import TelemetryError
from fabricgym._infrastructure.telemetry.otel.tailer import SpoolTailer

pytestmark = pytest.mark.unit


def _req(name: str, n: int) -> dict[str, Any]:
    return {
        "resourceMetrics": [
            {
                "resource": {},
                "scopeMetrics": [
                    {
                        "scope": {},
                        "metrics": [
                            {
                                "name": name,
                                "gauge": {
                                    "dataPoints": [
                                        {"timeUnixNano": str(i + 1), "asDouble": float(i)}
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


def _line(req: dict[str, Any]) -> bytes:
    return (json.dumps(req) + "\n").encode()


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    spool, parts = tmp_path / "spool", tmp_path / "parts"
    spool.mkdir()
    parts.mkdir()
    return spool, parts


def test_partial_line_waits_for_newline(dirs: tuple[Path, Path]) -> None:
    spool, parts = dirs
    line = _line(_req("m", 2))
    with (spool / "metrics.jsonl").open("ab") as f:
        f.write(line[:10])
    tailer = SpoolTailer(spool, parts, roll_interval_s=60)
    assert tailer.drain()["metrics"] == 0
    with (spool / "metrics.jsonl").open("ab") as f:
        f.write(line[10:])
    assert tailer.drain()["metrics"] == 2


def test_roll_now_writes_parts_and_counts_rows(dirs: tuple[Path, Path]) -> None:
    spool, parts = dirs
    (spool / "metrics.jsonl").write_bytes(_line(_req("m", 3)) + _line(_req("m", 2)))
    tailer = SpoolTailer(spool, parts, roll_interval_s=60)
    tailer.drain()
    tailer.roll_now()
    assert tailer.rows_written()["otel_metrics_gauge"] == 5
    assert len(list((parts / "otel_metrics_gauge").glob("part-*.parquet"))) == 1


def test_missing_spool_files_are_not_an_error(dirs: tuple[Path, Path]) -> None:
    spool, parts = dirs
    tailer = SpoolTailer(spool, parts, roll_interval_s=60)
    assert tailer.drain() == {"metrics": 0, "logs": 0, "traces": 0}


def test_subscription_receives_only_named_metrics(dirs: tuple[Path, Path]) -> None:
    spool, parts = dirs
    (spool / "metrics.jsonl").write_bytes(
        _line(_req("train.epoch.duration", 2)) + _line(_req("other", 3))
    )
    seen: list[Any] = []
    tailer = SpoolTailer(spool, parts, roll_interval_s=60)
    tailer.subscribe(["train.epoch.duration"], seen.append)
    tailer.drain()
    assert [d.name for d in seen] == ["train.epoch.duration", "train.epoch.duration"]


def test_thread_rolls_on_interval_and_stop_flushes(dirs: tuple[Path, Path]) -> None:
    spool, parts = dirs
    tailer = SpoolTailer(spool, parts, roll_interval_s=0.2, poll_interval_s=0.02)
    tailer.start()
    (spool / "metrics.jsonl").write_bytes(_line(_req("m", 1)))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not list((parts / "otel_metrics_gauge").glob("part-*")):
        time.sleep(0.05)
    assert list((parts / "otel_metrics_gauge").glob("part-*"))
    with (spool / "metrics.jsonl").open("ab") as f:
        f.write(_line(_req("m", 4)))
    tailer.stop()
    assert tailer.rows_written()["otel_metrics_gauge"] == 5
    tailer.check()


def test_callback_failure_fails_check(dirs: tuple[Path, Path]) -> None:
    spool, parts = dirs
    tailer = SpoolTailer(spool, parts, roll_interval_s=60, poll_interval_s=0.02)

    def boom(_dp: Any) -> None:
        raise ValueError("subscriber bug")

    tailer.subscribe(["m"], boom)
    tailer.start()
    (spool / "metrics.jsonl").write_bytes(_line(_req("m", 1)))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and tailer.error is None:
        time.sleep(0.02)
    with pytest.raises(TelemetryError, match="tailer failed"):
        tailer.check()
    tailer.stop(raise_errors=False)


def test_stop_rejects_truncated_last_line(dirs: tuple[Path, Path]) -> None:
    spool, parts = dirs
    (spool / "metrics.jsonl").write_bytes(_line(_req("m", 1))[:-5])
    tailer = SpoolTailer(spool, parts, roll_interval_s=60)
    with pytest.raises(TelemetryError, match="truncated"):
        tailer.stop()


def test_callback_failure_during_drain_surfaces_via_check(dirs: tuple[Path, Path]) -> None:
    spool, parts = dirs
    (spool / "metrics.jsonl").write_bytes(_line(_req("m", 2)))
    tailer = SpoolTailer(spool, parts, roll_interval_s=60)

    def boom(_dp: Any) -> None:
        raise ValueError("subscriber bug")

    tailer.subscribe(["m"], boom)
    assert tailer.drain()["metrics"] == 2  # drain itself does not raise
    with pytest.raises(TelemetryError, match="subscriber bug"):
        tailer.check()
    with pytest.raises(TelemetryError, match="tailer failed"):
        tailer.stop()


def test_malformed_line_is_sticky_on_caller_thread_drain(dirs: tuple[Path, Path]) -> None:
    spool, parts = dirs
    (spool / "metrics.jsonl").write_bytes(_line(_req("m", 1)) + b"{bad\n" + _line(_req("m", 3)))
    tailer = SpoolTailer(spool, parts, roll_interval_s=60)
    with pytest.raises(TelemetryError, match="tailer failed"):
        tailer.drain()
    with pytest.raises(TelemetryError, match="tailer failed"):
        tailer.check()
    with pytest.raises(TelemetryError, match="tailer failed"):
        tailer.stop()


def test_second_start_is_rejected(dirs: tuple[Path, Path]) -> None:
    spool, parts = dirs
    tailer = SpoolTailer(spool, parts, roll_interval_s=60, poll_interval_s=0.02)
    tailer.start()
    with pytest.raises(RuntimeError, match="already started"):
        tailer.start()
    tailer.stop()
