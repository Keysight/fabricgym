"""Atomic write helpers for run-critical artifacts.

Writes go to a sibling `.tmp` path first, then `os.replace` into place —
atomic on POSIX. A SIGKILL / crash / disk-full mid-write leaves the
target untouched instead of producing a truncated file that downstream
loaders would treat as valid.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def _tmp_sibling(path: Path) -> Path:
    return path.with_name(path.name + ".tmp")


def atomic_write_text(path: Path, content: str) -> None:
    tmp = _tmp_sibling(path)
    tmp.write_text(content)
    os.replace(tmp, path)


@contextmanager
def atomic_path(path: Path) -> Iterator[Path]:
    """Yield a temp path; on clean exit, atomically rename to `path`.

    On exception, the temp file is removed and `path` is left untouched.
    Use for writers that take a filename (e.g. pandas `to_parquet`).
    """
    tmp = _tmp_sibling(path)
    try:
        yield tmp
    except BaseException:
        if tmp.exists():
            tmp.unlink()
        raise
    else:
        os.replace(tmp, path)
