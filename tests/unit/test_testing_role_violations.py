"""testing.role_violations judges a frame as a report run does."""

import pandas as pd
import pytest

from fabricgym import reporting, testing

pytestmark = pytest.mark.unit

SCHEMA = reporting.TableSchema(
    columns=[reporting.Column("pair", str), reporting.Column("p99_us", float)],
    row_grain=("pair",),
)


def test_a_conforming_frame_has_no_violations_and_ints_pass_as_float():
    assert (
        testing.role_violations(pd.DataFrame({"pair": ["a", "b"], "p99_us": [1, 2]}), SCHEMA) == []
    )


def test_missing_columns_wrong_dtypes_and_duplicate_grain_are_reported():
    assert testing.role_violations(pd.DataFrame({"pair": ["a"]}), SCHEMA) == [
        "column 'p99_us' is missing from the frame"
    ]
    (wrong,) = testing.role_violations(pd.DataFrame({"pair": ["a"], "p99_us": ["x"]}), SCHEMA)
    assert wrong.startswith("column 'p99_us'")
    (dupe,) = testing.role_violations(
        pd.DataFrame({"pair": ["a", "a"], "p99_us": [1.0, 2.0]}), SCHEMA
    )
    assert "duplicate rows" in dupe


def test_a_role_spec_is_checked_against_its_schema():
    role = reporting.RoleSpec("acme.pair_latency", "1", SCHEMA)
    assert testing.role_violations(pd.DataFrame({"pair": ["a"]}), role) == [
        "column 'p99_us' is missing from the frame"
    ]
