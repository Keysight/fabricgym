# fabricgym/_reporting/workspace/catalog.py
"""Which runs a results tree holds, and what state each is in
(docs/site/contributing/design/runs-workspace.md#catalog).

A directory under the runs directory (``runs/`` in the results root)
is a run when it has a ``manifest.json``, an ``.in_progress.<name>`` marker,
or ``telemetry/otel/``.
Anything else (counters, caches, stray files) is not a run and is not
listed. Liveness and manifest validity reuse ``fabricgym._results``' own
rules, so a viewer and the run sweep never disagree about a run."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from fabricgym._infrastructure.telemetry.otel.reader import otel_dir
from fabricgym._infrastructure.telemetry.otel.sql import glob_chars_in

# The sweep's own rules, so a viewer and the sweep never disagree.
from fabricgym._results.run_scope import (
    _is_valid_manifest,
    _marker_owner_alive,
)

RunState = Literal["live", "finished", "incomplete"]
"""Where a run is in its life: `live` (still writing), `finished` (committed) or `incomplete` (ended without a manifest).

Since: v1.0.0
"""


@dataclass(frozen=True)
class RunEntry:
    """One run directory as the catalog sees it: id, path, `state`, manifest and whether it is queryable.

    Listed by [`QueryService.entries`][fabricgym.runs.QueryService.entries]; a
    run still being written, one that finished and one that ended without a
    manifest are all listed, told apart by `state`.

    Since: v1.0.0
    """

    run_id: str
    """The run's directory name."""
    path: Path
    """The run's directory."""
    state: RunState
    """Whether the run is `live`, `finished` or `incomplete`."""
    manifest: dict | None
    """The parsed `manifest.json`, or `None` when there is none to read."""
    manifest_path: Path | None
    """The run's manifest file, or `None` when the run has none.

    Set whenever the file exists, even when it does not parse. Reach the
    manifest file through this rather than by its name.

    Since: v1.0.0
    """
    reason: str | None
    """Why the run is `incomplete`, else `None`."""
    queryable: bool
    """Whether a query can read the run's tables."""
    manifest_mtime_ns: int | None
    """The manifest's modification time in nanoseconds, or `None` without a manifest."""

    @property
    def fingerprint(self) -> tuple[str, str, int | None]:
        """Changes whenever anything the workspace caches for this run could.

        Opaque: compare two fingerprints for equality only. Its shape and
        contents are not part of the contract and may change in any release.
        """
        return (self.run_id, self.state, self.manifest_mtime_ns)


def _entry(runs: Path, path: Path) -> RunEntry | None:
    marker = runs / f".in_progress.{path.name}"
    manifest_path = path / "manifest.json"
    if not (manifest_path.exists() or marker.exists() or otel_dir(path).exists()):
        return None
    manifest: dict | None = None
    mtime: int | None = None
    reason: str | None = None
    if marker.exists() and _marker_owner_alive(marker):
        state: RunState = "live"
    elif manifest_path.exists():
        # A run being written or swept can change under us at any step, and one
        # failure must not abort the whole listing.
        try:
            mtime = manifest_path.stat().st_mtime_ns
            if not _is_valid_manifest(manifest_path):
                raise ValueError("manifest.json does not parse")
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            if manifest_path.exists():
                state, reason = "incomplete", "manifest.json does not parse"
            else:
                mtime = None
                state, reason = (
                    "incomplete",
                    (
                        "no manifest.json (stale in-progress marker)"
                        if marker.exists()
                        else "no manifest.json"
                    ),
                )
        else:
            if isinstance(loaded, dict):
                state, manifest = "finished", loaded
            else:
                state, reason = "incomplete", "manifest.json is not a JSON object"
    elif marker.exists():
        state, reason = "incomplete", "no manifest.json (stale in-progress marker)"
    else:
        state, reason = "incomplete", "no manifest.json"
    found = glob_chars_in(path)
    queryable = not found
    if found:
        reason = (
            f"path contains {' '.join(found)}, which chDB's file() treats as glob "
            "characters; rename the run directory to query it"
        )
    return RunEntry(
        run_id=path.name,
        path=path,
        state=state,
        manifest=manifest,
        manifest_path=manifest_path if manifest_path.exists() else None,
        reason=reason,
        queryable=queryable,
        manifest_mtime_ns=mtime,
    )


def scan(runs: Path) -> list[RunEntry]:
    """Every run under ``runs``, newest run id first."""
    runs = Path(runs)
    if not runs.is_dir():
        raise FileNotFoundError(f"runs directory not found: {runs}")
    entries = []
    for path in runs.iterdir():
        if path.name.startswith(".") or not path.is_dir():
            continue
        entry = _entry(runs, path)
        if entry is not None:
            entries.append(entry)
    return sorted(entries, key=lambda e: e.run_id, reverse=True)
