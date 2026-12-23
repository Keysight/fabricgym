"""Format-dispatching readers for plugin-emitted tabular artifacts.

Plugins declare a ``source_key`` on each ChartSpec / DiffSpec that names a
file inside ``trial["files"]``. The on-disk format is determined by the
file's extension, not by fabricgym. This module picks the right pandas
reader per extension so chart rendering and diff dispatch stay
format-neutral.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd


class UnsupportedArtifactFormat(ValueError):
    """Raised when an artifact's extension has no registered reader."""


def read_artifact(path: Path) -> pd.DataFrame:
    """Load a plugin artifact into a DataFrame, dispatching on extension.

    The reader is chosen by the file's suffix, case-insensitively: ``.csv``,
    ``.parquet``, ``.json`` (one JSON document) or ``.ndjson`` (one record
    per line). A plugin picks the format of its own artifacts; this is how a
    report source or test reads one back without caring which it chose. The
    whole file is loaded.

    Args:
        path: Artifact file, typically ``run_dir / trial["files"][source_key]``.

    Returns:
        The file's table, as pandas reads it for that format.

    Raises:
        UnsupportedArtifactFormat: The suffix is none of the four above.

    Since: v1.0.0
    """
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return pd.read_csv(path)
    if suffix == ".parquet":
        return pd.read_parquet(path)
    if suffix in {".json", ".ndjson"}:
        return pd.read_json(path, lines=suffix == ".ndjson")
    raise UnsupportedArtifactFormat(
        f"no reader for {path.name!r} (supported: .csv, .parquet, .json, .ndjson)"
    )


def read_artifact_columns(path: Path) -> list[str]:
    """Return just the column names of a plugin artifact (cheap header peek).

    Used by ``artifacts diff`` to decide which DiffSpec applies to a metric
    without loading the whole file. Falls back to a full load for formats
    that don't support a cheap header read.
    """
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return list(pd.read_csv(path, nrows=0).columns)
    if suffix == ".parquet":
        # pyarrow can read schema-only; pandas read_parquet doesn't expose
        # that cleanly. Use the engine directly.
        import pyarrow.parquet as pq

        names: list[str] = list(pq.read_schema(path).names)
        return names
    if suffix in {".json", ".ndjson"}:
        # JSON has no schema-only mode; full load.
        return list(read_artifact(path).columns)
    raise UnsupportedArtifactFormat(
        f"no reader for {path.name!r} (supported: .csv, .parquet, .json, .ndjson)"
    )
