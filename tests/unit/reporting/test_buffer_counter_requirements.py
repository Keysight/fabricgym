from fabricgym import reporting


def test_buffer_counter_catalog_is_public():
    assert reporting.BUFFER_COUNTERS == (
        reporting.SHARED_WATERMARK_COUNTER,
        reporting.WATERMARK_COUNTER,
        reporting.CURRENT_OCCUPANCY_COUNTER,
    )
    assert reporting.SHARED_WATERMARK_COUNTER.metric == "fabricgym_queue_shared_watermark_bytes"
    assert reporting.WATERMARK_COUNTER.is_peak is True
    assert reporting.CURRENT_OCCUPANCY_COUNTER.is_peak is False


def test_diagnostic_telemetry_check_is_public():
    assert callable(reporting.has_diagnostic_telemetry)
