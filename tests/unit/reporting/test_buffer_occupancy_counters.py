"""The buffer-occupancy section charts whichever queue buffer counters a run has.

Switches expose different SAI queue buffer counters: one platform reports the
shared-buffer watermark, another only the whole-queue watermark plus the
current occupancy. The collector keeps all three as separate metrics; the
report decides what to show. A counter the switch doesn't expose is a stated
result (a finding), not a coverage gap, as long as some other counter is
there. A run with no queue buffer telemetry at all gets one gap for the
section, not one per counter.
"""

from __future__ import annotations

import pandas as pd
import pytest

from fabricgym._reporting.buffer_counters import (
    CURRENT_OCCUPANCY_COUNTER,
    SHARED_WATERMARK_COUNTER,
    WATERMARK_COUNTER,
)
from fabricgym._reporting.tables import (
    TABLE_COLUMNS,
    build_queue_occupancy,
    build_queue_total_watermarks,
    build_queue_watermarks,
)

pytestmark = pytest.mark.unit

SHARED = "fabricgym_queue_shared_watermark_bytes"
TOTAL = "fabricgym_queue_watermark_bytes"
CURRENT = "fabricgym_queue_current_occupancy_bytes"

BUFFER_CHARTS = ("buffer_watermarks", "buffer_total_watermarks", "buffer_current_occupancy")


def _rows(metric: str, values: tuple[float, ...]) -> list[dict]:
    return [
        {
            "metric": metric,
            "timestamp": 1000 * (i + 1),
            "value": value,
            "node": "leaf1",
            "interface": "Ethernet1",
            "queue": "3",
            "qdisc": "",
        }
        for i, value in enumerate(values)
    ]


def _run(sample_manifest, write_run, name: str, *metrics: tuple[str, tuple[float, ...]]):
    from fabricgym._reporting.resolve import StoredRun

    rows = [row for metric, values in metrics for row in _rows(metric, values)]
    if not rows:
        # Switch telemetry with no queue buffer counter in it.
        rows = _rows("fabricgym_iface_out_octets", (0.0, 1.0e9))
    return StoredRun.from_dir(write_run(sample_manifest, name=name, timeseries=pd.DataFrame(rows)))


def _buffer_statuses(run) -> dict[str, tuple[str, str]]:
    from fabricgym._reporting.resolve import check
    from tests.unit.reporting.fixtures_reports import buffer_counters_report

    compat = check(buffer_counters_report(), [run])
    assert compat.refusals == []
    keys = {"buffer_occupancy", *BUFFER_CHARTS}
    return {e.key: (e.status, e.message) for e in compat.elements if e.key in keys}


def test_a_switch_without_the_shared_watermark_charts_the_counters_it_has(
    sample_manifest, write_run
):
    run = _run(
        sample_manifest,
        write_run,
        "no-shared",
        (TOTAL, (8192.0, 16384.0)),
        (CURRENT, (0.0, 12288.0)),
    )
    statuses = _buffer_statuses(run)

    assert statuses["buffer_total_watermarks"][0] == "render"
    assert statuses["buffer_current_occupancy"][0] == "render"
    status, message = statuses["buffer_watermarks"]
    assert status == "finding"
    assert "does not expose" in message
    assert "queue watermark" in message and "current occupancy" in message


def test_a_switch_with_only_the_shared_watermark_says_so_for_the_others(sample_manifest, write_run):
    run = _run(sample_manifest, write_run, "shared-only", (SHARED, (8192.0, 16384.0)))
    statuses = _buffer_statuses(run)

    assert statuses["buffer_watermarks"][0] == "render"
    for key in ("buffer_total_watermarks", "buffer_current_occupancy"):
        status, message = statuses[key]
        assert status == "finding", key
        assert "shared-buffer watermark" in message


def test_a_run_without_queue_buffer_telemetry_collapses_to_one_note(
    sample_manifest, write_run, tmp_path
):
    """The section states one sentence in the page body instead of three
    chart placeholders. The coverage list still names every gap with its
    own reason, as it does for a single-tier fabric's health section."""
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import buffer_counters_report

    run = _run(sample_manifest, write_run, "no-queues")
    res = generate(buffer_counters_report(), [run], output_dir=tmp_path / "report")

    gaps = {g.key: g.message for g in res.unmet if g.key in {"buffer_occupancy", *BUFFER_CHARTS}}
    assert gaps["buffer_occupancy"] == "No per-queue buffer occupancy data available."
    assert set(gaps) == {"buffer_occupancy", *BUFFER_CHARTS}
    assert [f.key for f in res.findings if f.key in BUFFER_CHARTS] == []

    body, anchor, _ = res.html_path.read_text().partition('<h2 id="coverage">')
    assert anchor, "the coverage section is missing, so this split proves nothing"
    section = body[body.index("Buffer Occupancy Analysis") :]
    assert section.count("No per-queue buffer occupancy data available.") == 1
    assert "No per-queue watermark data available." not in section
    assert "No per-queue current occupancy data available." not in section


def test_a_quiet_counter_is_a_finding_per_counter(sample_manifest, write_run):
    run = _run(
        sample_manifest,
        write_run,
        "quiet-total",
        (TOTAL, (512.0, 1024.0)),
        (CURRENT, (0.0, 256.0)),
    )
    statuses = _buffer_statuses(run)

    status, message = statuses["buffer_total_watermarks"]
    assert status == "finding"
    assert "1024 B" in message and "noise floor" in message
    status, message = statuses["buffer_current_occupancy"]
    assert status == "finding"
    assert "256 B" in message and "between polls" in message


@pytest.mark.parametrize(
    ("builder", "slug", "metric", "value_column"),
    [
        (build_queue_watermarks, "queue_watermarks", SHARED, "watermark_bytes"),
        (build_queue_total_watermarks, "queue_total_watermarks", TOTAL, "watermark_bytes"),
        (build_queue_occupancy, "queue_occupancy", CURRENT, "occupancy_bytes"),
    ],
)
def test_each_counter_has_its_own_source(
    sample_manifest, write_run, builder, slug, metric, value_column
):
    run = _run(
        sample_manifest,
        write_run,
        f"all-{slug}",
        (SHARED, (5000.0,)),
        (TOTAL, (6000.0,)),
        (CURRENT, (7000.0,)),
    )
    df = builder(run.loader)
    assert list(df.columns) == TABLE_COLUMNS[slug]
    expected = {SHARED: 5000.0, TOTAL: 6000.0, CURRENT: 7000.0}[metric]
    assert df[value_column].tolist() == [expected]


def test_counter_metrics_match_the_collector():
    from fabricgym._infrastructure.telemetry.exporter import GNMIC_METRICS

    for counter in (SHARED_WATERMARK_COUNTER, WATERMARK_COUNTER, CURRENT_OCCUPANCY_COUNTER):
        assert counter.metric in GNMIC_METRICS
