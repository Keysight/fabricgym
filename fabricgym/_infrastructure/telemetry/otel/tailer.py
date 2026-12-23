# fabricgym/_infrastructure/telemetry/otel/tailer.py
"""Tails the collector's OTLP JSON spool into rolling Parquet parts.

Runs as a thread in the FabricGym run process. Each spool line is one OTLP
export request; a line without its newline yet is left for the next read.
Spool rotation is disabled in the collector config, so each signal is one
growing file.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import structlog

from fabricgym._application.exceptions import TelemetryError
from fabricgym._domain.otel import OtelDatapoint
from fabricgym._infrastructure.telemetry.otel.mapping import (
    map_request,
    number_datapoints,
)
from fabricgym._infrastructure.telemetry.otel.schema import DATA_TABLES, SIGNALS
from fabricgym._infrastructure.telemetry.otel.writer import TableRoller

logger = structlog.get_logger(__name__)

Callback = Callable[[OtelDatapoint], None]


class SpoolTailer:
    def __init__(
        self,
        spool_dir: Path,
        parts_root: Path,
        roll_interval_s: float,
        poll_interval_s: float = 0.1,
    ) -> None:
        self._spool = spool_dir
        self._roll_interval = roll_interval_s
        self._poll_interval = poll_interval_s
        self._rollers = {t: TableRoller(parts_root, t) for t in DATA_TABLES}
        self._offsets = dict.fromkeys(SIGNALS, 0)
        self._partial = dict.fromkeys(SIGNALS, b"")
        self.decoded: dict[str, int] = dict.fromkeys(SIGNALS, 0)
        self._subs: list[tuple[frozenset[str], Callback]] = []
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_roll = time.monotonic()
        self.error: BaseException | None = None

    def subscribe(self, metric_names: Iterable[str], callback: Callback) -> None:
        with self._lock:
            self._subs.append((frozenset(metric_names), callback))

    def _record_error(self, exc: BaseException) -> None:
        with self._lock:
            if self.error is None:
                logger.error("otel_tailer_failed", error=str(exc))
                self.error = exc

    def _ingest(self, signal: str, request: dict[str, Any]) -> None:
        mapped = map_request(signal, request)
        for table, rows in mapped.items():
            self._rollers[table].append(rows)
        self.decoded[signal] += sum(len(rows) for rows in mapped.values())
        if signal == "metrics" and self._subs:
            for point in number_datapoints(request):
                for names, callback in self._subs:
                    if point.name in names:
                        try:
                            callback(point)
                        except Exception as exc:  # surfaced by check()
                            self._record_error(exc)

    def _read(self, signal: str) -> int:
        path = self._spool / f"{signal}.jsonl"
        if not path.exists():
            return 0
        with path.open("rb") as f:
            f.seek(self._offsets[signal])
            data = f.read()
        if not data:
            return 0
        self._offsets[signal] += len(data)
        *lines, rest = (self._partial[signal] + data).split(b"\n")
        self._partial[signal] = rest
        for line in lines:
            if line.strip():
                self._ingest(signal, json.loads(line))
        return len(lines)

    def drain(self) -> dict[str, int]:
        """Read every signal to EOF now; returns decoded items per signal."""
        with self._lock:
            try:
                while sum(self._read(s) for s in SIGNALS):
                    pass
            except Exception as exc:
                # Offsets already advanced past the failed read: the rest of
                # that read is lost, so the failure must be sticky.
                self._record_error(exc)
                self.check()
            return dict(self.decoded)

    def roll_now(self) -> None:
        with self._lock:
            try:
                for roller in self._rollers.values():
                    roller.roll()
            except Exception as exc:
                self._record_error(exc)
                self.check()
            self._last_roll = time.monotonic()

    def rows_written(self) -> dict[str, int]:
        with self._lock:
            return {t: r.rows_written for t, r in self._rollers.items()}

    def _run(self) -> None:
        try:
            while not self._stop_event.is_set():
                self.drain()
                if time.monotonic() - self._last_roll >= self._roll_interval:
                    self.roll_now()
                self._stop_event.wait(self._poll_interval)
        except BaseException as exc:  # recorded, re-raised by check()/stop()
            self._record_error(exc)

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("SpoolTailer already started")
        self._thread = threading.Thread(target=self._run, name="otel-spool-tailer", daemon=True)
        self._thread.start()

    def check(self) -> None:
        if self.error is not None:
            raise TelemetryError(f"OTLP spool tailer failed: {self.error}") from self.error

    def stop(self, raise_errors: bool = True) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join()
        try:
            if self.error is None:
                self.drain()
                self.roll_now()
                truncated = [s for s, rest in self._partial.items() if rest.strip()]
                if truncated:
                    raise TelemetryError(f"OTLP spool ends with a truncated line: {truncated}")
        except BaseException as exc:
            self._record_error(exc)
        if raise_errors:
            self.check()
