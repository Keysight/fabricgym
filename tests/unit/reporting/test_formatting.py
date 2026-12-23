"""format_msg_size: legend and tick labels for message sizes."""

import pytest

from fabricgym._reporting.render.core.formatting import format_msg_size

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("mb", "label"),
    [
        (128, "128 MB"),
        (1024, "1 GB"),
        (0.5, "512 KB"),
        (1.5, "1.5 MB"),
        # A workload that pads its payload records 32 MB as 32.015625 MB.
        (32.015625, "32 MB"),
        (512.015625, "512 MB"),
        (1000.0, "1000 MB"),
    ],
)
def test_message_size_labels_round_to_three_significant_figures(mb, label):
    assert format_msg_size(mb) == label


def test_message_size_label_helper_is_public():
    from fabricgym.reporting import format_msg_size as public

    assert public is format_msg_size
    assert public(1024.0) == "1 GB"
    assert public(0.5) == "512 KB"
