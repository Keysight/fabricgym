"""A chart whose plotted columns hold no value is a gap, not a blank plot.

Found on a hardware-traffic-generator run: with no measured link bandwidth,
every row's utilization was null, and the chart drew empty axes with
nothing to say why.
"""

import pandas as pd
import pytest

from fabricgym._domain.visualization import LineSpec
from fabricgym._reporting.generate import generate
from fabricgym._reporting.report import Chart, Report, Section
from fabricgym._reporting.sources import SourceSpec

pytestmark = pytest.mark.unit

REPORT = Report(
    id="test.utilization",
    title="Utilization",
    sections=[
        Section(
            key="perf",
            title="Performance",
            per_fabric=False,
            charts=[
                Chart(
                    id="utilization_trend",
                    chart=LineSpec(
                        title="Bandwidth Utilization",
                        source="t.utilization",
                        x="message_size_mb",
                        y="bandwidth_utilization_pct",
                    ),
                )
            ],
        )
    ],
)


def _source(utilization: list) -> SourceSpec:
    frame = pd.DataFrame(
        {"message_size_mb": [256.0, 1024.0, 4096.0], "bandwidth_utilization_pct": utilization}
    )
    return SourceSpec(name="t.utilization", builder=lambda _loader: frame)


def test_all_null_utilization_is_a_gap_naming_the_column(stored_run, tmp_path):
    result = generate(
        REPORT,
        [stored_run],
        output_dir=tmp_path / "out",
        extra_sources=[_source([None, None, None])],
    )

    assert not any(k.startswith("utilization_trend") for k in result.figure_digest)
    (gap,) = [u for u in result.unmet if u.key.startswith("utilization_trend")]
    assert "bandwidth_utilization_pct" in gap.message


def test_utilization_with_values_still_draws(stored_run, tmp_path):
    result = generate(
        REPORT,
        [stored_run],
        output_dir=tmp_path / "out",
        extra_sources=[_source([45.5, 72.0, 95.5])],
    )

    assert any(k.startswith("utilization_trend") for k in result.figure_digest)
    assert not [u for u in result.unmet if u.key.startswith("utilization_trend")]
