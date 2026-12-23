"""gnmic_target_state must be in the gnmic-detected metric list so
parquet export captures target up/down state for the freshness panel.

See docs/site/contributing/design/telemetry.md#target-health-and-freshness.
"""

import pytest

from fabricgym._infrastructure.telemetry.exporter import GNMIC_METRICS


@pytest.mark.unit
def test_gnmic_target_state_in_gnmic_metrics() -> None:
    assert "gnmic_target_state" in GNMIC_METRICS
