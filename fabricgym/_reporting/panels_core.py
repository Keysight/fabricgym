"""Core's panels: OpenTelemetry semantic-convention metrics, which are not
workload-specific, plus logs (docs/site/contributing/design/runs-workspace.md#panels).
A workload's own metrics (what an epoch means, say) are its plugin's panels."""

from __future__ import annotations

from fabricgym._domain.panels import Panel, Requires
from fabricgym._domain.visualization import LineSpec, TableColumnSpec, TableSpec

_GAUGE = "otel.otel_metrics_gauge"
_WINDOW = (
    "has({run_ids:Array(String)}, run_id) "
    "AND TimeUnix BETWEEN fromUnixTimestamp64Milli({start_ms:Int64}) "
    "AND fromUnixTimestamp64Milli({end_ms:Int64})"
)
_HOST_GPU = "concat(ResourceAttributes['host.name'], ' gpu', Attributes['gpu'])"
_HOST_DEVICE = "concat(ResourceAttributes['host.name'], ' ', Attributes['device'])"
_HOST = "ResourceAttributes['host.name']"
_HOST_DEVICE_PID = (
    "concat(ResourceAttributes['host.name'], ' ', Attributes['device'], ' pid ', Attributes['pid'])"
)


def _gauge(stem: str, tab: str, title: str, metric: str, series: str, y_axis: str) -> Panel:
    return Panel(
        id=f"fabricgym.{stem}",
        title=title,
        tab=tab,
        sql=(
            "SELECT run_id, toStartOfInterval(TimeUnix, INTERVAL {bucket:UInt32} SECOND) AS t, "
            f"{series} AS series, avg(Value) AS value FROM {_GAUGE} "
            f"WHERE MetricName = '{metric}' AND {_WINDOW} "
            "GROUP BY run_id, t, series ORDER BY t"
        ),
        chart=LineSpec(
            title=title,
            x="t",
            y="value",
            color_by="series",
            source_key="panel",
            x_axis="time",
            y_axis=y_axis,
        ),
        requires=Requires(tables=(_GAUGE,), metrics=(metric,)),
        time_column="t",
    )


_SPECS: list[tuple[str, str, str, str, str, str]] = [
    (
        "gpu_utilization",
        "GPU",
        "GPU utilization",
        "system.gpu.utilization",
        _HOST_GPU,
        "utilization",
    ),
    (
        "gpu_memory_utilization",
        "GPU",
        "GPU memory utilization",
        "system.gpu.memory.utilization",
        _HOST_GPU,
        "utilization",
    ),
    ("gpu_temperature", "GPU", "GPU temperature", "system.gpu.temperature", _HOST_GPU, "°C"),
    ("gpu_power_draw", "GPU", "GPU power draw", "system.gpu.power.draw", _HOST_GPU, "W"),
    ("gpu_clock_sm", "GPU", "GPU SM clock", "system.gpu.clock.sm", _HOST_GPU, "MHz"),
    (
        "gpu_throttle_hw_slowdown",
        "GPU",
        "GPU throttle: hardware slowdown",
        "system.gpu.throttle.hw_slowdown",
        _HOST_GPU,
        "active",
    ),
    (
        "gpu_throttle_power_cap",
        "GPU",
        "GPU throttle: power cap",
        "system.gpu.throttle.power_cap",
        _HOST_GPU,
        "active",
    ),
    (
        "gpu_throttle_thermal",
        "GPU",
        "GPU throttle: thermal",
        "system.gpu.throttle.thermal",
        _HOST_GPU,
        "active",
    ),
    (
        "gpu_process_count",
        "GPU",
        "GPU process count",
        "system.gpu.process.count",
        _HOST_GPU,
        "processes",
    ),
    (
        "ib_rcv_data_rate",
        "RDMA",
        "IB receive data rate",
        "system.infiniband.port_rcv_data_rate",
        _HOST_DEVICE,
        "rate",
    ),
    (
        "ib_xmit_data_rate",
        "RDMA",
        "IB transmit data rate",
        "system.infiniband.port_xmit_data_rate",
        _HOST_DEVICE,
        "rate",
    ),
    (
        "ib_rcv_packets_rate",
        "RDMA",
        "IB receive packet rate",
        "system.infiniband.port_rcv_packets_rate",
        _HOST_DEVICE,
        "packets/s",
    ),
    (
        "ib_xmit_packets_rate",
        "RDMA",
        "IB transmit packet rate",
        "system.infiniband.port_xmit_packets_rate",
        _HOST_DEVICE,
        "packets/s",
    ),
    ("ib_qp_count", "RDMA", "IB queue pairs", "system.infiniband.qp_count", _HOST_DEVICE, "QPs"),
    (
        "nvlink_tx_rate",
        "NVLink",
        "NVLink transmit rate",
        "system.gpu.nvlink.tx.rate",
        _HOST_GPU,
        "rate",
    ),
    (
        "nvlink_rx_rate",
        "NVLink",
        "NVLink receive rate",
        "system.gpu.nvlink.rx.rate",
        _HOST_GPU,
        "rate",
    ),
    (
        "nvlink_tx_utilization",
        "NVLink",
        "NVLink transmit utilization",
        "system.gpu.nvlink.tx.utilization",
        _HOST_GPU,
        "utilization",
    ),
    (
        "nvlink_rx_utilization",
        "NVLink",
        "NVLink receive utilization",
        "system.gpu.nvlink.rx.utilization",
        _HOST_GPU,
        "utilization",
    ),
    (
        "cpu_utilization",
        "CPU",
        "System CPU utilization",
        "system.cpu.utilization",
        _HOST,
        "utilization",
    ),
    (
        "process_cpu_utilization",
        "CPU",
        "Process CPU utilization",
        "process.cpu.utilization",
        _HOST,
        "utilization",
    ),
    (
        "process_cpu_utilization_tree",
        "CPU",
        "Process tree CPU utilization",
        "process.cpu.utilization_tree",
        _HOST,
        "%",
    ),
    ("process_memory_usage", "CPU", "Process memory usage", "process.memory.usage", _HOST, "bytes"),
    (
        "process_memory_virtual",
        "CPU",
        "Process virtual memory",
        "process.memory.virtual",
        _HOST,
        "bytes",
    ),
    ("qp_count", "QP", "Queue pairs per process", "process.rdma.qp.count", _HOST_DEVICE_PID, "QPs"),
    ("qp_pct", "QP", "Queue-pair share per process", "process.rdma.qp.pct", _HOST_DEVICE_PID, "%"),
    (
        "qp_rx_read_requests",
        "QP",
        "RDMA read requests received",
        "process.rdma.qp.rx_read_requests",
        _HOST_DEVICE_PID,
        "requests",
    ),
    (
        "qp_rx_write_requests",
        "QP",
        "RDMA write requests received",
        "process.rdma.qp.rx_write_requests",
        _HOST_DEVICE_PID,
        "requests",
    ),
    (
        "qp_rx_read_pct",
        "QP",
        "RDMA read share received",
        "process.rdma.qp.rx_read_pct",
        _HOST_DEVICE_PID,
        "%",
    ),
    (
        "qp_rx_write_pct",
        "QP",
        "RDMA write share received",
        "process.rdma.qp.rx_write_pct",
        _HOST_DEVICE_PID,
        "%",
    ),
]

LOGS = Panel(
    id="fabricgym.logs",
    title="Logs",
    tab="Logs",
    sql=(
        "SELECT run_id, Timestamp AS ts, SeverityText AS severity, "
        "ResourceAttributes['host.name'] AS host, Body AS body FROM otel.otel_logs "
        "WHERE has({run_ids:Array(String)}, run_id) "
        "AND ({severity:String} = '' OR SeverityText = {severity:String}) "
        "ORDER BY Timestamp DESC LIMIT 5000"
    ),
    chart=TableSpec(
        title="Logs",
        source_key="panel",
        columns=[
            TableColumnSpec(col="ts", label="Time (UTC)"),
            TableColumnSpec(col="severity", label="Severity"),
            TableColumnSpec(col="host", label="Host"),
            TableColumnSpec(col="body", label="Message"),
        ],
    ),
    requires=Requires(tables=("otel.otel_logs",)),
)

TRACES = Panel(
    id="fabricgym.traces",
    title="Traces",
    tab="Traces",
    sql=(
        "SELECT run_id, Timestamp AS ts, ServiceName AS service, SpanName AS span, "
        "Duration / 1000000 AS duration_ms, StatusCode AS status FROM otel.otel_traces "
        "WHERE has({run_ids:Array(String)}, run_id) ORDER BY Timestamp DESC LIMIT 5000"
    ),
    chart=TableSpec(
        title="Traces",
        source_key="panel",
        columns=[
            TableColumnSpec(col="ts", label="Time (UTC)"),
            TableColumnSpec(col="service", label="Service"),
            TableColumnSpec(col="span", label="Span"),
            TableColumnSpec(col="duration_ms", label="Duration (ms)"),
            TableColumnSpec(col="status", label="Status"),
        ],
    ),
    requires=Requires(tables=("otel.otel_traces",)),
)


def _counter_rate(stem: str, title: str, metric: str, y_axis: str) -> Panel:
    """A cumulative counter as a per-second rate between buckets.

    The first bucket of each series has no predecessor and is dropped. A
    decrease means the counter reset (driver reload, device restart) and is
    clamped to 0 rather than drawn as a huge negative."""
    return Panel(
        id=f"fabricgym.{stem}",
        title=title,
        tab="RDMA",
        sql=(
            "SELECT run_id, t, series, value FROM ("
            " SELECT run_id, t, series,"
            "  greatest(0, (v - lagInFrame(v) OVER w) / greatest(1, dateDiff('second', lagInFrame(t) OVER w, t))) AS value,"
            "  row_number() OVER (PARTITION BY run_id, series ORDER BY t) AS n"
            " FROM ("
            "  SELECT run_id, toStartOfInterval(TimeUnix, INTERVAL {bucket:UInt32} SECOND) AS t, "
            f"  {_HOST_DEVICE} AS series, max(Value) AS v FROM {_GAUGE} "
            f"  WHERE MetricName = '{metric}' AND {_WINDOW} GROUP BY run_id, t, series)"
            " WINDOW w AS (PARTITION BY run_id, series ORDER BY t ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)"
            ") WHERE n > 1 ORDER BY t"
        ),
        chart=LineSpec(
            title=title,
            x="t",
            y="value",
            color_by="series",
            source_key="panel",
            x_axis="time",
            y_axis=y_axis,
        ),
        requires=Requires(tables=(_GAUGE,), metrics=(metric,)),
        time_column="t",
    )


_COUNTERS: list[tuple[str, str, str, str]] = [
    (
        "ib_rcv_errors_rate",
        "IB receive errors rate",
        "system.infiniband.port_rcv_errors",
        "errors/s",
    ),
    (
        "ib_xmit_discards_rate",
        "IB transmit discards rate",
        "system.infiniband.port_xmit_discards",
        "errors/s",
    ),
    ("ib_xmit_wait_rate", "IB transmit wait rate", "system.infiniband.port_xmit_wait", "ticks/s"),
    (
        "ib_out_of_buffer_rate",
        "IB out of buffer rate",
        "system.infiniband.out_of_buffer",
        "errors/s",
    ),
    (
        "ib_out_of_sequence_rate",
        "IB out of sequence rate",
        "system.infiniband.out_of_sequence",
        "packets/s",
    ),
    (
        "ib_packet_seq_err_rate",
        "IB packet sequence errors rate",
        "system.infiniband.packet_seq_err",
        "errors/s",
    ),
    (
        "ib_local_ack_timeout_rate",
        "IB local ACK timeouts rate",
        "system.infiniband.local_ack_timeout_err",
        "errors/s",
    ),
    (
        "roce_ecn_marked_rate",
        "RoCE ECN-marked packets rate",
        "system.infiniband.np_ecn_marked_roce_packets",
        "packets/s",
    ),
    (
        "roce_cnp_handled_rate",
        "RoCE CNPs handled rate",
        "system.infiniband.rp_cnp_handled",
        "packets/s",
    ),
    (
        "roce_adp_retrans_rate",
        "RoCE adaptive retransmissions rate",
        "system.infiniband.roce_adp_retrans",
        "retrans/s",
    ),
]

PANELS: list[Panel] = (
    [_gauge(*spec) for spec in _SPECS]
    + [_counter_rate(*spec) for spec in _COUNTERS]
    + [LOGS, TRACES]
)
