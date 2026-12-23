"""The machine-readable record written alongside a generated report.

A report's HTML is for a person; this is the same conclusions in a form a
caller can assert on and a later run can diff against. It carries the
report's id, its verdict, every acceptance-criterion result, every stated
finding, every gap, the provenance of each run it read, and a digest of
every figure it drew.

Three decisions are worth stating.

**It is versioned from this first release.** ``SIDECAR_SCHEMA_VERSION`` is
``1`` and ships with the format rather than being retrofitted the first
time the shape changes, because by then every already-written sidecar is
unversioned and indistinguishable from the new shape.

**Numpy scalars are coerced here, at the one serialization boundary.**
``np.float64`` subclasses ``float`` and passes ``json.dump`` silently,
which is what makes this class of bug so quiet: ``np.int64`` and
``np.bool_`` subclass nothing and raise ``TypeError`` instead, so a
document that serialized fine yesterday fails the moment an integer column
reaches it. This has already broken manifest saving in this repo once.
``jsonable`` therefore normalizes every numpy scalar (and array), rather
than trusting call sites to know which of their values came from pandas.
Non-finite floats become ``null`` for the same reason: ``json.dump``
happily writes bare ``NaN``, which no strict parser accepts, and an
unpopulated congestion counter is NaN all the way through.

**The figure digest fingerprints data, not markup.** A report's section
titles can be identical while every number in it has moved, so a
characterization test that compares titles cannot catch a regression in
what the charts actually plot. ``figure_digest`` records, per figure, the
trace count, each trace's kind and point count, each trace's first and
last ``(x, y)``, and a checksum over every value the trace carries. It is
emitted where the figures are built, which is the only place the data is
in hand.

The checksum is not redundant with the endpoints, it is the part that
actually works. ``first``/``last`` see two points per trace, so an
interior value moves unnoticed — and worse, a ``go.Heatmap``'s ``x`` and
``y`` are merely its axis *labels* while ``z`` holds every number a reader
looks at, so two heatmaps over one rank grid with completely different
latencies had byte-identical digests. Same for a table's middle column.
A digest that cannot see those reports confidence it does not have, which
is worse than no digest at all. The endpoints stay because they are what a
human reads when a comparison fails; the checksum is what makes the
comparison sound.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import numpy as np
import pandas as pd
import plotly.graph_objects as go

from fabricgym._utils.atomic import atomic_write_text

if TYPE_CHECKING:  # pragma: no cover - typing only
    from fabricgym._reporting.criteria import CriterionResult
    from fabricgym._reporting.resolve import ElementStatus, StoredRun

SIDECAR_SCHEMA_VERSION = 2
"""2 (2026-10-12): a report without criteria records verdict ``"no_criteria"``,
where 1 recorded ``"unevaluable"``."""
"""The sidecar document's schema version, shipped with its first release."""


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------


def jsonable(value: Any) -> Any:
    """``value`` with every numpy scalar, array and non-finite float coerced.

    Recursive and total: it is applied to the whole document rather than to
    the fields thought to be at risk, because the risky ones are exactly
    the ones nobody expects (see the module docstring). An object of a type
    with no JSON equivalent degrades to its ``repr`` instead of raising —
    the sidecar is a record of what happened, and losing the whole record
    to one unserializable field would be the worse failure.
    """
    if isinstance(value, np.generic):
        # Must precede the float branch: `np.float64` *is* a `float`, so
        # testing for `float` first would leave it un-normalized.
        return jsonable(value.item())
    if isinstance(value, np.ndarray):
        return [jsonable(item) for item in value.tolist()]
    if isinstance(value, Mapping):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [jsonable(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (int, str)):
        return value
    return repr(value)


# ---------------------------------------------------------------------------
# Provenance
# ---------------------------------------------------------------------------

_UNKNOWN = "unknown"


@dataclass(frozen=True)
class RunProvenance:
    """What one run's manifest says about where its numbers came from.

    Every field is read from a manifest that may not carry it, so each
    defaults to ``"unknown"`` rather than to a promise. That is not
    defensive habit: no manifest is required to carry a git sha or a tool
    version, and stored runs routinely have ``git_sha: null``.

    Lives here, with the serializer, rather than in ``generate`` or
    ``html``: it is a record shaped for the document, and both renderers
    need to read it without importing each other.
    """

    label: str
    run_id: str
    run_dir: str
    timestamp: str
    manifest_schema_version: str
    tool_version: str
    python_version: str
    git_sha: str
    workload: str
    topology_type: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    def rows(self) -> list[tuple[str, str]]:
        """``(label, value)`` pairs in the order provenance renders them."""
        return [
            ("Fabric", self.label),
            ("Run id", self.run_id),
            ("Run directory", self.run_dir),
            ("Recorded at", self.timestamp),
            ("Workload", self.workload),
            ("Topology type", self.topology_type),
            ("FabricGym version", self.tool_version),
            ("Python", self.python_version),
            ("Manifest schema", self.manifest_schema_version),
            ("Git sha", self.git_sha),
        ]


def read_provenance(run: StoredRun) -> RunProvenance:
    """One run's provenance, reading only fields a manifest actually has."""
    manifest = run.manifest
    environment = manifest.get("environment") or {}
    tags = manifest.get("tags") or {}
    topology = manifest.get("topology") or {}
    return RunProvenance(
        label=run.label,
        run_id=_text(manifest.get("run_id")),
        run_dir=run.loader.run_path.name,
        timestamp=_text(manifest.get("timestamp")),
        manifest_schema_version=_text(manifest.get("schema_version")),
        tool_version=_text(environment.get("fabricgym_version")),
        python_version=_text(environment.get("python_version")),
        git_sha=_text(manifest.get("git_sha")),
        workload=_text(tags.get("workload")),
        topology_type=_text(topology.get("type")),
    )


def _text(value: Any) -> str:
    """``value`` as display text, with absent and null alike reading unknown."""
    if value is None or value == "":
        return _UNKNOWN
    return str(value)


# ---------------------------------------------------------------------------
# Figure digest
# ---------------------------------------------------------------------------


def figure_digest(fig: go.Figure) -> dict[str, Any]:
    """A compact fingerprint of what ``fig`` plots.

    ``traces`` is the trace count; ``kinds`` each trace's plotly type;
    ``points`` each trace's point count; ``first``/``last`` each trace's
    first and last ``[x, y]`` (``null`` for a trace with no points, so all
    five arrays stay positionally aligned); and ``checksums`` a checksum
    per trace over
    every value it carries (see ``_data_vectors`` for which fields those
    are, and the module docstring for why the endpoints alone are not
    enough). A trace exposing neither ``x`` nor ``y`` — a ``go.Table``,
    whose data lives in ``cells.values`` — reports its first and last cell
    columns as its endpoints.
    """
    points: list[int] = []
    first: list[Any] = []
    last: list[Any] = []
    kinds: list[str] = []
    checksums: list[str] = []
    for trace in fig.data:
        xs, ys = _trace_vectors(trace)
        count = max(len(xs), len(ys))
        points.append(count)
        kinds.append(str(getattr(trace, "type", "") or ""))
        checksums.append(_checksum(_data_vectors(trace)))
        # Padded, never skipped: these arrays are read positionally against
        # `points` and `kinds` when someone hand-diffs two digests, and a
        # skipped entry would silently shift every trace after it.
        first.append([_at(xs, 0), _at(ys, 0)] if count else None)
        last.append([_at(xs, count - 1), _at(ys, count - 1)] if count else None)
    return cast(
        "dict[str, Any]",
        jsonable(
            {
                "traces": len(fig.data),
                "points": points,
                "first": first,
                "last": last,
                "kinds": kinds,
                "checksums": checksums,
            }
        ),
    )


CHECKSUM_LENGTH = 16
"""Hex characters kept from each trace checksum.

64 bits: collisions are not a realistic concern for comparing one figure
against its own baseline, and a short string keeps a document a human
occasionally reads readable.
"""


def _checksum(vectors: Sequence[Sequence[Any]]) -> str:
    """A stable checksum over ``vectors``, in order.

    ``hashlib``, never the built-in ``hash()``: that is randomized per
    process for ``str`` unless ``PYTHONHASHSEED`` is fixed, so a digest
    built on it would compare unequal against its own committed baseline.
    Vectors are separated, so the same values regrouped — a transposed
    pivot, say — is a different checksum, which is right: it is a different
    chart.
    """
    hasher = hashlib.sha256()
    for vector in vectors:
        hasher.update(b"|")
        for value in vector:
            hasher.update(_canonical(value).encode("utf-8"))
            hasher.update(b",")
    return hasher.hexdigest()[:CHECKSUM_LENGTH]


def _canonical(value: Any) -> str:
    """``value`` as the text the checksum hashes.

    Numbers are formatted to 12 significant digits, which makes the
    checksum independent of the two things that would otherwise produce
    false parity failures: an ``int64``/``float64`` spelling difference
    between two runs' frames (``5`` and ``5.0`` hash alike, the same
    discipline ``_row_key_text`` applies), and float noise beyond the 12th
    digit. Twelve is a deliberate figure and is pinned from both sides by
    tests: six would collapse values that differ at the seventh digit, and
    seventeen would let last-bit noise break a committed baseline.

    Non-finite values hash as their own names rather than being dropped, so
    a column that turned into NaN is a detected change, and each gets a
    *distinct* name so a ratio column going from NaN to infinity is one
    too. ``None`` keeps its own label as well, rather than sharing NaN's:
    both render as an em dash, but collapsing them would let a column that
    changed from absent to NaN compare equal, and of a gate's two error
    directions only that one can certify a report nobody checked.

    ``bool`` is handled before ``int`` on purpose (``True`` is an ``int``
    in Python): a boolean rendered as its integer value would hash
    identically to a column that had flipped from ``True`` to ``1``.
    """
    raw = value.item() if isinstance(value, np.generic) else value
    if raw is None:
        return "null"
    if isinstance(raw, bool):
        return "true" if raw else "false"
    if isinstance(raw, (int, float)):
        if isinstance(raw, float) and not math.isfinite(raw):
            # Byte-identical to what the `:.12g` below would produce for
            # these three values, and kept anyway rather than simplified
            # away: every committed baseline depends on these exact labels,
            # so they are stated here instead of inherited from `%g`'s
            # formatting of non-finites. No test can tell this branch's
            # presence from its absence -- but the assumption underneath it
            # *is* tested, by
            # `test_the_number_format_spells_non_finites_the_way_the_labels
            # _assume`: if a Python release ever changed how `%g` spells
            # these values, that fails loudly instead of silently
            # invalidating every stored baseline.
            return "nan" if math.isnan(raw) else ("inf" if raw > 0 else "-inf")
        return f"{raw:.12g}"
    return str(raw)


def _data_vectors(trace: Any) -> list[Sequence[Any]]:
    """Every field of ``trace`` holding data a reader would notice changing.

    The renderer emits four trace types, and this covers all of them:
    ``name`` (the series' own legend label -- two series swapping labels is
    a wrong chart, and nothing else here would notice), ``x``/``y``
    (scatter, bar, heatmap axis labels), ``z`` row by row (a heatmap's
    actual values), ``text`` (a scatter's point labels, built from a
    ``label_template`` over arbitrary columns, so independent of
    ``x``/``y``), and ``cells.values`` column by column (a table).

    Two fields are deliberately omitted, both verified empirically against
    every spec kind this renderer emits. ``customdata`` is a re-format of
    ``x`` by the one renderer that sets it, so it carries no independent
    information. ``error_y`` is always an empty container here -- a
    confidence band is drawn as its own pair of filled traces, whose ``y``
    is hashed like any other.
    """
    vectors: list[Sequence[Any]] = []
    series = getattr(trace, "name", None)
    if series is not None:
        vectors.append([series])
    for name in ("x", "y", "text"):
        vector = _vector(getattr(trace, name, None))
        if vector:
            vectors.append(vector)
    vectors.extend(_matrix_rows(getattr(trace, "z", None)))
    cells = getattr(trace, "cells", None)
    for column in getattr(cells, "values", None) or []:
        vectors.append(_vector(column))
    return vectors


def _matrix_rows(z: Any) -> list[Sequence[Any]]:
    """``z`` as one vector per row, or one vector when it is already flat."""
    if z is None:
        return []
    if isinstance(z, np.ndarray):
        z = z.tolist()
    if not isinstance(z, (list, tuple)):
        return []
    if z and isinstance(z[0], (list, tuple, np.ndarray)):
        return [_vector(row) for row in z]
    return [list(z)]


def _trace_vectors(trace: Any) -> tuple[Sequence[Any], Sequence[Any]]:
    xs = _vector(getattr(trace, "x", None))
    ys = _vector(getattr(trace, "y", None))
    if xs or ys:
        return xs, ys
    cells = getattr(trace, "cells", None)
    columns = [_vector(column) for column in (getattr(cells, "values", None) or [])]
    if not columns:
        return (), ()
    return columns[0], columns[-1]


def _vector(value: Any) -> Sequence[Any]:
    if value is None:
        return ()
    if isinstance(value, np.ndarray):
        return [_instant_as_ns(v) for v in value.tolist()]
    if isinstance(value, (list, tuple)):
        return [_instant_as_ns(v) for v in value]
    return ()


def _instant_as_ns(value: Any) -> Any:
    """A datetime-like ``value`` as integer nanoseconds since the epoch.

    ``datetime.datetime``, ``np.datetime64`` and ``pd.Timestamp`` name the
    same instant three ways, and which one a figure carries depends on the
    pandas version that built it. The digest fingerprints the instant, so
    all three become one integer; anything else passes through unchanged,
    which keeps every non-time figure's digest as it was. Naive values are
    read as UTC.
    """
    if isinstance(value, (datetime.datetime, np.datetime64)):
        return pd.Timestamp(value).value
    return value


def _at(values: Sequence[Any], index: int) -> Any:
    return values[index] if index < len(values) else None


# ---------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------


def sidecar_document(
    *,
    report_id: str,
    title: str,
    verdict: str,
    criteria: Sequence[CriterionResult],
    findings: Sequence[ElementStatus],
    unmet: Sequence[ElementStatus],
    provenance: Sequence[RunProvenance],
    requirements: Sequence[str],
    figure_digest: Mapping[str, Any],
) -> dict[str, Any]:
    """The full sidecar document, already coerced for ``json.dump``."""
    return cast(
        "dict[str, Any]",
        jsonable(
            {
                "schema_version": SIDECAR_SCHEMA_VERSION,
                "report_id": report_id,
                "title": title,
                "verdict": verdict,
                "criteria": [asdict(result) for result in criteria],
                "findings": [asdict(status) for status in findings],
                "unmet": [asdict(status) for status in unmet],
                "provenance": [item.as_dict() for item in provenance],
                "requirements": list(requirements),
                "figure_digest": dict(figure_digest),
            }
        ),
    )


def write_sidecar(path: Path, document: Mapping[str, Any]) -> None:
    """Write ``document`` to ``path`` atomically.

    ``allow_nan=False`` on purpose: reaching it means something bypassed
    ``jsonable``, and a loud failure beats a document only some parsers can
    read. Sorted keys and a trailing newline keep two sidecars diffable,
    which is the point of writing one.
    """
    atomic_write_text(path, json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n")
