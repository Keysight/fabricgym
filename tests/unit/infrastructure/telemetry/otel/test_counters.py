import http.server
import threading

import pytest

from fabricgym._infrastructure.telemetry.otel.counters import fetch_counters, parse_counters

pytestmark = pytest.mark.unit

# Shape captured from otelcol-contrib 0.162.0's :8888/metrics (no _total suffix).
SAMPLE = """\
# HELP otelcol_exporter_sent_metric_points Number of metric points successfully sent.
# TYPE otelcol_exporter_sent_metric_points counter
otelcol_exporter_sent_metric_points{exporter="file/metrics",otel_scope_name="x"} 2000
otelcol_exporter_sent_metric_points{exporter="clickhouse/kt"} 1900
otelcol_exporter_send_failed_metric_points{exporter="clickhouse/kt"} 7
otelcol_receiver_accepted_metric_points{receiver="otlp",transport="grpc"} 1500
otelcol_receiver_accepted_metric_points{receiver="otlp",transport="http"} 500
otelcol_receiver_accepted_metric_points{receiver="otlp_json_file/metrics",transport="file"} 1900
otelcol_receiver_refused_log_records{receiver="otlp",transport="http"} 3
otelcol_receiver_accepted_spans{receiver="otlp",transport="grpc"} 11
otelcol_exporter_sent_spans{exporter="file/traces"} 9
otelcol_exporter_sent_log_records{exporter="file/logs"} 4
otelcol_exporter_enqueue_failed_log_records{exporter="file/logs"} 2
otelcol_process_uptime 12.5
"""


def test_sums_transports_and_selects_by_label() -> None:
    c = parse_counters(SAMPLE)
    assert c.receiver_accepted("metrics") == 2000
    assert c.receiver_accepted("metrics", receiver="otlp_json_file/metrics") == 1900
    assert c.exporter_sent("metrics", "file/metrics") == 2000
    assert c.exporter_sent("metrics", "clickhouse/kt") == 1900
    assert c.exporter_send_failed("metrics", "clickhouse/kt") == 7
    assert c.receiver_refused("logs") == 3


def test_missing_series_read_as_zero() -> None:
    c = parse_counters(SAMPLE)
    assert c.exporter_send_failed("metrics", "file/metrics") == 0
    assert c.receiver_accepted("traces", receiver="otlp_json_file/traces") == 0
    assert c.exporter_enqueue_failed("logs", "clickhouse/kt") == 0
    assert c.receiver_refused("traces") == 0


def test_each_signal_reads_its_own_suffix() -> None:
    c = parse_counters(SAMPLE)
    assert c.receiver_accepted("traces") == 11
    assert c.exporter_sent("traces", "file/traces") == 9
    assert c.exporter_sent("logs", "file/logs") == 4
    assert c.exporter_enqueue_failed("logs", "file/logs") == 2
    # metrics series must not leak into other signals
    assert c.exporter_sent("traces", "file/metrics") == 0
    assert c.exporter_sent("logs", "file/metrics") == 0
    assert c.receiver_accepted("logs") == 0


@pytest.mark.parametrize("text", ["", "# HELP x y\n", 'otelcol_x_total{a="b"} 1 1700000000\n'])
def test_text_without_otelcol_samples_is_an_error(text: str) -> None:
    with pytest.raises(ValueError, match="no otelcol_ samples"):
        parse_counters(text)


def test_fetch_counters_reads_over_http() -> None:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = SAMPLE.encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        c = fetch_counters(f"http://127.0.0.1:{server.server_port}/metrics", timeout=5.0)
    finally:
        server.shutdown()
        server.server_close()
    assert c.receiver_accepted("metrics") == 2000
