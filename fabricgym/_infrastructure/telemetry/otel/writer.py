"""Rolling Parquet parts, run-end compaction and spool compression.

Parts are exposed only by atomic rename: a reader that sees a Parquet file
under its final name before its footer is written fails.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from fabricgym._infrastructure.telemetry.otel.schema import DATA_TABLES, arrow_schema

_COPY_CHUNK = 1 << 20


class TableRoller:
    """Buffers one table's rows and writes them as numbered parts."""

    def __init__(self, parts_root: Path, table: str) -> None:
        self.table = table
        self.directory = parts_root / table
        self._schema = arrow_schema(table)
        self._rows: list[dict[str, Any]] = []
        self._next = 0
        self.rows_written = 0

    def append(self, rows: list[dict[str, Any]]) -> None:
        self._rows.extend(rows)

    def roll(self) -> Path | None:
        if not self._rows:
            return None
        self.directory.mkdir(parents=True, exist_ok=True)
        table = pa.Table.from_pylist(self._rows, schema=self._schema)
        name = f"part-{self._next:05d}.parquet"
        tmp = self.directory / f".{name}.tmp"
        final = self.directory / name
        pq.write_table(table, tmp)
        os.replace(tmp, final)
        self._next += 1
        self.rows_written += table.num_rows
        self._rows = []
        return final


def _compact_table(parts_dir: Path, out_path: Path, table: str) -> int:
    parts = sorted(parts_dir.glob("part-*.parquet"))
    if not parts:
        return 0
    schema = arrow_schema(table)
    tmp = out_path.with_name(f".{out_path.name}.tmp")
    rows = 0
    with pq.ParquetWriter(tmp, schema) as out:
        for part in parts:
            for batch in pq.ParquetFile(part).iter_batches():
                out.write_table(pa.Table.from_batches([batch], schema=schema))
                rows += batch.num_rows
    os.replace(tmp, out_path)
    shutil.rmtree(parts_dir)
    return rows


def compact_all(otel_dir: Path) -> dict[str, int]:
    """Merge each table's parts into ``<table>.parquet``; streaming, never in memory."""
    parts_root = otel_dir / "parts"
    counts: dict[str, int] = {}
    if not parts_root.exists():
        return counts
    for table in DATA_TABLES:
        parts_dir = parts_root / table
        if parts_dir.exists():
            rows = _compact_table(parts_dir, otel_dir / f"{table}.parquet", table)
            if rows:
                counts[table] = rows
    if not any(parts_root.iterdir()):
        parts_root.rmdir()
    return counts


def compress_spool(spool_dir: Path) -> None:
    """zstd-compress every ``*.jsonl`` spool file in place (``*.jsonl.zst``)."""
    for path in sorted(spool_dir.glob("*.jsonl")):
        final = path.with_name(path.name + ".zst")
        tmp = path.with_name(f".{final.name}.tmp")
        with path.open("rb") as src, pa.CompressedOutputStream(str(tmp), "zstd") as dst:
            while chunk := src.read(_COPY_CHUNK):
                dst.write(chunk)
        os.replace(tmp, final)
        path.unlink()
