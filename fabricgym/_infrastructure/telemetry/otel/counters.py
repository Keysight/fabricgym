"""The collector's own pipeline counters (Prometheus text from its metrics port)."""

from __future__ import annotations

import re
import urllib.request
from dataclasses import dataclass

_SUFFIX = {"metrics": "metric_points", "logs": "log_records", "traces": "spans"}
_LINE = re.compile(r"^(otelcol_\w+)(?:\{(.*)\})?\s+(\S+)$")
_LABEL = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')


@dataclass(frozen=True)
class CollectorCounters:
    samples: tuple[tuple[str, frozenset[tuple[str, str]], float], ...]

    def _sum(self, name: str, **labels: str) -> int:
        wanted = set(labels.items())
        return int(sum(value for n, have, value in self.samples if n == name and wanted <= have))

    def receiver_accepted(self, signal: str, receiver: str = "otlp") -> int:
        return self._sum(f"otelcol_receiver_accepted_{_SUFFIX[signal]}", receiver=receiver)

    def receiver_refused(self, signal: str, receiver: str = "otlp") -> int:
        return self._sum(f"otelcol_receiver_refused_{_SUFFIX[signal]}", receiver=receiver)

    def exporter_sent(self, signal: str, exporter: str) -> int:
        return self._sum(f"otelcol_exporter_sent_{_SUFFIX[signal]}", exporter=exporter)

    def exporter_send_failed(self, signal: str, exporter: str) -> int:
        return self._sum(f"otelcol_exporter_send_failed_{_SUFFIX[signal]}", exporter=exporter)

    def exporter_enqueue_failed(self, signal: str, exporter: str) -> int:
        return self._sum(f"otelcol_exporter_enqueue_failed_{_SUFFIX[signal]}", exporter=exporter)


def parse_counters(text: str) -> CollectorCounters:
    samples = []
    for line in text.splitlines():
        if m := _LINE.match(line.strip()):
            labels = frozenset(_LABEL.findall(m.group(2) or ""))
            samples.append((m.group(1), labels, float(m.group(3))))
    if not samples:
        raise ValueError(
            "no otelcol_ samples found in the collector metrics text; "
            "unexpected format (a healthy collector always emits otelcol_process_* series)"
        )
    return CollectorCounters(tuple(samples))


def fetch_counters(url: str, timeout: float = 5.0) -> CollectorCounters:
    with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 - localhost
        return parse_counters(response.read().decode())
