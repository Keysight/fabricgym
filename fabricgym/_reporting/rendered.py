"""A run's rendered report files: where they are written and how they are listed."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal


def run_reports_dir(results_root: Path, run_id: str) -> Path:
    """Where ``fabricgym run --report`` writes a run's reports.

    That is ``reports/<run_id>`` in the results root, beside ``runs/``.

    Args:
        results_root: The results root holding ``runs/`` and ``reports/``.
        run_id: The run the reports belong to.

    Returns:
        The directory, which may not exist.

    Since: v1.0.0
    """
    return results_root / "reports" / run_id


@dataclass(frozen=True)
class RenderedReport:
    """One rendered report file found for a run, with what its sidecar records.

    ``rendered_reports`` returns these. The sidecar is the small JSON file a report's
    generator writes beside the report file; it carries the title and verdict a
    caller shows in a listing, so the report file itself need not be opened.

    Since: v1.0.0
    """

    root: Path
    """The reports directory the file was found under."""
    location: Literal["run", "results"]
    """Where the file was found: `run`, in the run's own directory, or `results`,
    where ``fabricgym run --report`` writes (``run_reports_dir``).

    Since: v1.0.0
    """
    html: Path
    """The rendered report file."""
    sidecar: Mapping[str, Any]
    """The parsed sidecar next to the report file, as
    [`generate`][fabricgym.reporting.generate] wrote it; empty when it is
    missing, unreadable, not JSON, or not a JSON object.

    A reader can rely on these keys in a sidecar `generate` wrote, and should
    treat any other key as unstable:

    - `title` (str): the report's title.
    - `verdict` (str): `pass`, `fail`, `unevaluable`, or `no_criteria` for a
      report with no criteria. A sidecar written before `no_criteria` existed
      records `unevaluable` with an empty `criteria` for such a report.
    - `criteria` (list of mappings): one per evaluated criterion, each with
      at least `id`, `statement` and `status` (`pass`, `fail` or `unevaluable`).

    A sidecar written by something other than `generate` may lack any of them,
    so read them with `.get`."""


def _sidecar(html: Path) -> Mapping[str, Any]:
    path = html.with_name(f"{html.stem}.sidecar.json")
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def rendered_reports(run_dir: Path, results_root: Path, run_id: str) -> list[RenderedReport]:
    """The rendered reports a run has, from every place they are kept.

    Looks in ``run_dir / "reports"`` first, then in ``run_reports_dir(results_root,
    run_id)``. A directory that does not exist is skipped. Within a directory the
    ``*.html`` files come recursively, sorted by path, and a file whose resolved path
    lies outside the resolved directory (a symlink out of it) is left out.

    Args:
        run_dir: The run's stored directory.
        results_root: The results root holding ``reports/``.
        run_id: The run's id.

    Returns:
        One entry per report file, in the order described above.

    Since: v1.0.0
    """
    out: list[RenderedReport] = []
    places: tuple[tuple[Path, Literal["run", "results"]], ...] = (
        (run_dir / "reports", "run"),
        (run_reports_dir(results_root, run_id), "results"),
    )
    for root, location in places:
        if not root.is_dir():
            continue
        resolved_root = root.resolve()
        for html in sorted(root.rglob("*.html")):
            if not html.resolve().is_relative_to(resolved_root):
                continue
            out.append(
                RenderedReport(root=root, location=location, html=html, sidecar=_sidecar(html))
            )
    return out
