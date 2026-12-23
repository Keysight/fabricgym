"""The CLI's run name: ``<topology>_<workload>_<sizes>mb``, within Run.name's limit."""

import pytest

from fabricgym._domain.run import descriptive_name

pytestmark = pytest.mark.unit


def test_sizes_are_whole_mb_joined_by_dashes():
    assert (
        descriptive_name("lab_trafficgen", [32.015625, 64.0078125, 512.0])
        == "lab_trafficgen_32-64-512mb"
    )


def test_no_sizes_leave_the_base_alone():
    assert descriptive_name("lab_trafficgen", []) == "lab_trafficgen"


def test_a_list_too_long_for_the_name_limit_keeps_its_range():
    sizes = [float(2**k) for k in range(5, 25)]  # 32 MB .. 16 TiB, twenty sizes
    name = descriptive_name("a-long-topology-name_trafficgen", sizes)
    assert name == "a-long-topology-name_trafficgen_32-to-16777216mb"
    assert len(name) <= 100


def test_a_base_too_long_for_any_sizes_is_returned_unchanged():
    base = "t" * 95
    assert descriptive_name(base, [32.0, 64.0]) == base
