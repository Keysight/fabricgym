"""TableSchema conformance checks."""

import pandas as pd
import pytest

from fabricgym._reporting.schema import Column, TableSchema, validate_frame

pytestmark = pytest.mark.unit

SCHEMA = TableSchema(
    columns=[
        Column("src_rank", int),
        Column("dst_rank", int),
        Column("latency_avg_ns", float, unit="ns"),
    ],
    row_grain=("src_rank", "dst_rank"),
)


def test_conforming_frame_has_no_violations():
    df = pd.DataFrame({"src_rank": [0, 1], "dst_rank": [1, 0], "latency_avg_ns": [1.5, 2.5]})
    assert validate_frame(df, SCHEMA) == []


def test_missing_column_is_reported_by_name():
    df = pd.DataFrame({"src_rank": [0], "dst_rank": [1]})
    violations = validate_frame(df, SCHEMA)
    assert [v.kind for v in violations] == ["missing_column"]
    assert violations[0].column == "latency_avg_ns"


def test_wrong_dtype_is_reported():
    df = pd.DataFrame({"src_rank": [0], "dst_rank": [1], "latency_avg_ns": ["slow"]})
    violations = validate_frame(df, SCHEMA)
    assert [v.kind for v in violations] == ["wrong_dtype"]
    assert "latency_avg_ns" in violations[0].detail


def test_int_column_accepts_float_free_integers():
    """Pandas widens ints to float64 on any NaN-bearing join; that is not drift."""
    df = pd.DataFrame({"src_rank": [0.0], "dst_rank": [1.0], "latency_avg_ns": [1.5]})
    assert validate_frame(df, SCHEMA) == []


def test_duplicate_row_grain_is_reported():
    df = pd.DataFrame({"src_rank": [0, 0], "dst_rank": [1, 1], "latency_avg_ns": [1.5, 2.5]})
    violations = validate_frame(df, SCHEMA)
    assert [v.kind for v in violations] == ["wrong_grain"]


def test_extra_columns_are_allowed():
    df = pd.DataFrame(
        {"src_rank": [0], "dst_rank": [1], "latency_avg_ns": [1.5], "vendor_extra": [9]}
    )
    assert validate_frame(df, SCHEMA) == []


def test_all_violation_kinds_are_returned_together():
    """Missing, dtype, and grain violations can all fire on the same frame."""
    schema = TableSchema(
        columns=[
            Column("src_rank", int),
            Column("dst_rank", int),
            Column("latency_avg_ns", float),
            Column("retransmits", int),
        ],
        row_grain=("src_rank", "dst_rank"),
    )
    df = pd.DataFrame({"src_rank": [0, 0], "dst_rank": [1, 1], "latency_avg_ns": ["slow", "slow"]})
    violations = validate_frame(df, schema)
    assert [v.kind for v in violations] == ["missing_column", "wrong_dtype", "wrong_grain"]
    assert violations[0].column == "retransmits"
    assert violations[1].column == "latency_avg_ns"
    assert violations[2].column is None


def test_undeclared_grain_column_missing_does_not_crash():
    """A row_grain name absent from both the frame and schema.columns must
    degrade to a violation, not raise KeyError out of df.duplicated()."""
    schema = TableSchema(columns=[Column("src_rank", int)], row_grain=("src_rank", "run_id"))
    df = pd.DataFrame({"src_rank": [0, 1]})
    violations = validate_frame(df, schema)
    assert [v.kind for v in violations] == ["missing_column"]
    assert violations[0].column == "run_id"


def test_bool_column_accepts_object_dtype_from_nan_bearing_join():
    """Pandas widens bool to object (not float64) on a NaN-bearing join."""
    schema = TableSchema(columns=[Column("flag", bool)])
    df = pd.DataFrame({"flag": pd.Series([True, False, None], dtype=object)})
    assert validate_frame(df, schema) == []


def test_bool_column_rejects_non_bool_object_values():
    schema = TableSchema(columns=[Column("flag", bool)])
    df = pd.DataFrame({"flag": pd.Series(["yes", "no"], dtype=object)})
    violations = validate_frame(df, schema)
    assert [v.kind for v in violations] == ["wrong_dtype"]


def test_str_column_accepts_pandas_string_dtype():
    schema = TableSchema(columns=[Column("label", str)])
    df = pd.DataFrame({"label": pd.Series(["a", "b"], dtype="string")})
    assert validate_frame(df, schema) == []


def test_str_column_accepts_categorical_of_str():
    schema = TableSchema(columns=[Column("label", str)])
    df = pd.DataFrame({"label": pd.Series(["a", "b"]).astype("category")})
    assert validate_frame(df, schema) == []


def test_int_column_rejects_infinite_value():
    schema = TableSchema(columns=[Column("src_rank", int)])
    df = pd.DataFrame({"src_rank": [0.0, float("inf")]})
    violations = validate_frame(df, schema)
    assert [v.kind for v in violations] == ["wrong_dtype"]


def test_fractional_value_message_names_the_defect():
    schema = TableSchema(columns=[Column("src_rank", int)])
    df = pd.DataFrame({"src_rank": [0.0, 1.5]})
    violations = validate_frame(df, schema)
    assert violations[0].kind == "wrong_dtype"
    assert "fractional" in violations[0].detail
    assert "1.5" in violations[0].detail
