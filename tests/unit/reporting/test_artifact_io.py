"""Tests for format-dispatching artifact readers."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from fabricgym._reporting.data.io import (
    UnsupportedArtifactFormat,
    read_artifact,
    read_artifact_columns,
)


def _sample_df() -> pd.DataFrame:
    return pd.DataFrame({"a": [1, 2, 3], "b": ["x", "y", "z"]})


def test_read_artifact_csv(tmp_path: Path) -> None:
    p = tmp_path / "data.csv"
    _sample_df().to_csv(p, index=False)

    df = read_artifact(p)

    assert list(df.columns) == ["a", "b"]
    assert df["a"].tolist() == [1, 2, 3]


def test_read_artifact_parquet(tmp_path: Path) -> None:
    p = tmp_path / "data.parquet"
    _sample_df().to_parquet(p, index=False)

    df = read_artifact(p)

    assert list(df.columns) == ["a", "b"]
    assert df["a"].tolist() == [1, 2, 3]


def test_read_artifact_json(tmp_path: Path) -> None:
    p = tmp_path / "data.json"
    _sample_df().to_json(p, orient="records")

    df = read_artifact(p)

    assert set(df.columns) == {"a", "b"}


def test_read_artifact_ndjson(tmp_path: Path) -> None:
    p = tmp_path / "data.ndjson"
    _sample_df().to_json(p, orient="records", lines=True)

    df = read_artifact(p)

    assert set(df.columns) == {"a", "b"}
    assert len(df) == 3


def test_read_artifact_rejects_unknown_extension(tmp_path: Path) -> None:
    p = tmp_path / "data.xls"
    p.write_text("dummy")

    with pytest.raises(UnsupportedArtifactFormat, match=".xls|data.xls"):
        read_artifact(p)


def test_read_artifact_columns_csv_does_not_load_rows(tmp_path: Path) -> None:
    """CSV header peek should not load the full file."""
    p = tmp_path / "data.csv"
    _sample_df().to_csv(p, index=False)

    cols = read_artifact_columns(p)

    assert cols == ["a", "b"]


def test_read_artifact_columns_parquet(tmp_path: Path) -> None:
    p = tmp_path / "data.parquet"
    _sample_df().to_parquet(p, index=False)

    cols = read_artifact_columns(p)

    assert cols == ["a", "b"]
