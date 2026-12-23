"""``generate()``: a report definition plus a set of runs, rendered.

This is the layer that turns the two values the rest of this design builds
-- a ``Report`` and a list of ``StoredRun`` -- into three things at once: an HTML
document a stakeholder reads, a versioned sidecar a machine reads, and a
``GenerateResult`` a caller asserts against. All three describe the *same*
evaluation, which is the point: a test that asserts a fabric passed and a
page that says so cannot disagree, because neither is recomputed from the
other.

**One resolution path, shared with ``check()``.** Generation calls
``check()`` and then resolves each chart's frame through
``resolve.resolve_binding`` -- the same function ``check()`` judges
availability with, against the same merged registry
(``resolve.effective_registry``) and the same per-run eligible source list.
Nothing here re-implements role resolution, adapter application or schema
validation. Where the two could still diverge is the *frame* each sees, so
they are given the same registry and the same source list and neither is
allowed a shortcut.

**``check()`` runs first and can refuse.** A report-scoped unmet
requirement means there is nothing left to render, so it raises
``ReportRefused`` listing every refusal, and nothing is written -- not even
a partial file. A refusal arrives in two shapes and both are handled: the
early phases refuse with no elements and no criteria because nothing had
been computed, while a report-scoped requirement that needed a built frame
refuses with both populated. The message is the same either way; the
difference is only what else ``check()`` had already concluded.

**Run labels are already disambiguated.** ``check()`` runs
``dedupe_topology_names`` over the loaders it is handed, in place, so two
runs of one fabric come back distinctly labelled. Generation therefore
reads labels *after* calling ``check()`` and never runs that pass itself:
it is idempotent by construction, but a second call is still a second
chance for these two to disagree about what a run is called.

**Element keys must be unique, and this is where that is enforced.** A
chart id becomes an HTML element id, a nav anchor and a sidecar digest key;
a section key becomes a section anchor. Worse, ``check()`` keys its
per-element outcomes by that one namespace, so a duplicate silently merges
two elements' classifications. Definition time deliberately permits
duplicates (nothing there renders), so the check lands here, and it
*raises*: renaming one silently would break the anchor its author wrote and
the digest key a caller asserts on. This repo's rule holds -- registry
questions degrade, authoring conflicts raise.

**Degradation is rendered, not hidden.** An element ``check()`` classified
``"unmet"`` renders its message (``ElementStatus.message``, which is the
most diagnostic of its reasons) in the slot its chart would have occupied;
a ``"finding"`` renders its stated result there and is collected under the
acceptance summary, never in the coverage gap list. A chart that survives
all of that and *still* shows the reader nothing -- a ``where`` filter that
emptied the frame, a spec the generic renderer refuses -- is recorded as a
gap too, discovered at render time rather than by ``check()``: what the
page shows and what the result object reports must be the same thing.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import structlog

from fabricgym._domain.visualization import ChartSpec, ExpandableTableSpec, TableSpec
from fabricgym._reporting._common import (
    build_fabric_color_map,
    build_interface_color_map,
    build_plugin_diagnostic_figs,
    plot_element_id,
)
from fabricgym._reporting.criteria import CriterionResult
from fabricgym._reporting.html import (
    Block,
    ChartBlock,
    DataTableBlock,
    SectionBlock,
    TableBlock,
    TableRow,
    render_document,
    section_anchor,
)
from fabricgym._reporting.render.chart_renderer import ChartRenderError, render_chart
from fabricgym._reporting.render.table_cells import table_cells
from fabricgym._reporting.report import Chart, Report, Section, WorkloadSlot
from fabricgym._reporting.resolve import (
    RUN_SET_LABEL,
    BindingKind,
    ElementStatus,
    StoredRun,
    build_run_set,
    check,
    effective_registry,
    eligible_sources,
    resolve_binding,
    run_set_spec,
)
from fabricgym._reporting.roles import RoleRegistry, default_role_registry
from fabricgym._reporting.sidecar import (
    figure_digest,
    read_provenance,
    sidecar_document,
    write_sidecar,
)
from fabricgym._reporting.sources import SourceRegistry, SourceSpec
from fabricgym._reporting.tables import default_source_registry
from fabricgym._utils.atomic import atomic_write_text

logger = structlog.get_logger(__name__)

Verdict = Literal["pass", "fail", "unevaluable", "no_criteria"]


class ReportRefused(RuntimeError):
    """The report cannot be generated over these runs at all.

    Raised rather than returned, and raised before anything is written: a
    refusal means a report-scoped requirement is unmet, so there is no
    partially-honest document to hand back. Every refusal ``check()``
    produced is listed, because fixing only the first is rarely enough.

    Since: v1.0.0
    """

    def __init__(self, report_id: str, refusals: Sequence[str]) -> None:
        self.report_id = report_id
        """The id of the report that was refused."""
        self.refusals = list(refusals)
        """Every refusal reason ``check()`` gave, one sentence each, in the
        order found: unmet report-scoped requirements, or sources that failed
        to build (naming the source and the run)."""
        listed = "\n".join(f"  - {reason}" for reason in self.refusals)
        super().__init__(f"report {report_id!r} cannot be generated over these runs:\n{listed}")


class DuplicateElementKeyError(ValueError):
    """Two elements of one report share a key.

    An authoring conflict with no safe default: the key is an HTML element
    id, a nav anchor, a sidecar digest key, and the key ``check()`` files an
    element's classification under. Mirrors
    ``criteria.DuplicateCriterionError`` and ``sources.DuplicateSourceError``
    -- two equally valid claims to one name, with nothing here entitled to
    pick a winner.
    """


class UnsafeElementKeyError(ValueError):
    """An element key cannot be used as an HTML identifier.

    Separate from ``DuplicateElementKeyError`` because it is a different
    authoring mistake with a different fix: one key is unusable, rather
    than two keys being indistinguishable.
    """


@dataclass(frozen=True)
class GenerateResult:
    """Where the output went, and what the report concluded.

    ``criteria``, ``findings`` and ``unmet`` are the same objects the page
    rendered from, so a caller asserting on them is asserting on the
    document. ``figure_digest`` fingerprints the data of every figure drawn,
    keyed by element key (``<chart id>`` for a chart rendered once over the
    run set, ``<chart id>@<run label>`` for one rendered per fabric) -- a
    characterization test comparing section titles cannot catch a chart
    whose numbers moved, and this can.

    Since: v1.0.0
    """

    html_path: Path
    """The written HTML page, ``<output_dir>/<stem>.html``."""
    sidecar_path: Path
    """The written machine-readable sidecar, ``<output_dir>/<stem>.sidecar.json``,
    holding the same verdict, criteria, findings and gaps."""
    verdict: Verdict
    """The overall verdict from ``criteria``: ``"fail"`` if any failed, else
    ``"unevaluable"`` if any could not be evaluated, else ``"pass"``;
    ``"no_criteria"`` when the report declares none."""
    criteria: list[CriterionResult]
    """One result per criterion, or per criterion and run for ``per_run``
    criteria."""
    findings: list[ElementStatus]
    """Stated results that rendered in an element's place; not gaps."""
    unmet: list[ElementStatus]
    """The coverage gaps: every element ``check()`` classified unmet, then
    every chart that passed ``check()`` yet drew nothing (a filter that
    emptied its frame, a spec the renderer refused)."""
    figure_digest: dict[str, dict] = field(default_factory=dict)
    """A fingerprint of each figure drawn, keyed as described above: trace
    count, trace kinds, point counts, first and last points, and a checksum
    per trace."""


def generate(
    report: Report,
    runs: Sequence[StoredRun],
    *,
    output_dir: Path | str,
    interactive: bool = True,
    filename_stem: str | None = None,
    source_registry: SourceRegistry = default_source_registry,
    role_registry: RoleRegistry = default_role_registry,
    extra_sources: Sequence[SourceSpec] = (),
    show_findings: bool = True,
) -> GenerateResult:
    """Render ``report`` over ``runs`` into ``output_dir``.

    Writes ``<stem>.html`` and ``<stem>.sidecar.json``, where ``stem``
    defaults to a filename-safe form of ``report.id`` so two reports can
    share one output directory without overwriting each other.

    ``interactive`` embeds live Plotly charts; ``False`` rasterizes them
    instead (which needs ``kaleido``) and omits both page scripts.

    Raises ``ReportRefused`` when ``check()`` refuses -- including when
    ``runs`` is empty -- and ``DuplicateElementKeyError`` when two of the
    report's elements share a key. Neither writes anything.

    This is the entry point a test or tool calls; [check][] answers the
    same questions without rendering, when only the verdicts are wanted.

    Args:
        report: The report definition to render.
        runs: The stored runs to report on, each one fabric in the page.
            Their loaders' display names may be changed in place to tell
            runs of one fabric apart (see [check][]).
        output_dir: Where the two files are written; created if missing.
        interactive: ``True`` embeds live Plotly charts; ``False`` embeds
            static images, which needs ``kaleido``.
        filename_stem: The output files' name without extension; ``None``
            derives one from ``report.id``.
        source_registry: Where chart and criterion bindings are looked up;
            the process-wide registry by default. Pass a separate one to
            isolate a test.
        role_registry: Where role bindings are looked up; the process-wide
            registry by default.
        extra_sources: Sources the report brings with it, registered beside
            ``source_registry`` for this call only. A name already registered
            raises ``DuplicateSourceError``.
        show_findings: ``False`` leaves findings off the page: the
            acceptance summary's Findings list, and every chart slot or
            section a finding stands in for. The sidecar and the result
            still carry them.

    Returns:
        Where the page and sidecar went, with the verdict, criteria results,
        findings and gaps they show.

    Example:
        ```python {.illustrative}
        from fabricgym.reporting import StoredRun, generate, load_report

        result = generate(
            load_report("fabricgym.workload_diagnostics"),
            [StoredRun.from_dir("results/run-a"), StoredRun.from_dir("results/run-b")],
            output_dir="out",
        )
        assert result.verdict in ("pass", "no_criteria")
        ```

    Since: v1.0.0
    """
    run_list = list(runs)
    _reject_duplicate_keys(report)

    compat = check(
        report,
        run_list,
        source_registry=source_registry,
        role_registry=role_registry,
        extra_sources=extra_sources,
    )
    if compat.refusals:
        raise ReportRefused(report.id, compat.refusals)

    # Labels are disambiguated at this point: `check()` ran
    # `dedupe_topology_names` over these loaders in place. Read them, never
    # re-apply the pass.
    registry = effective_registry(source_registry, extra_sources)
    frames = _FrameCache(
        source_registry=registry,
        role_registry=role_registry,
        sources_by_run={
            run.label: eligible_sources(run, source_registry=registry, extra=extra_sources)
            for run in run_list
        },
        runs=run_list,
    )
    loaders = [run.loader for run in run_list]
    colors = _ColorMaps(
        fabric=build_fabric_color_map(loaders),
        interface=build_interface_color_map(loaders),
    )

    statuses = _StatusIndex(compat.elements)
    digest: dict[str, dict] = {}
    render_gaps: list[ElementStatus] = []
    blocks = [
        block
        for entry in report.sections
        if (
            block := _section_block(
                entry, run_list, statuses, frames, colors, digest, render_gaps, show_findings
            )
        )
        is not None
    ]

    provenance = [read_provenance(run) for run in run_list]
    report_verdict = verdict(compat.criteria)
    gaps = [*compat.unmet, *render_gaps]
    html = render_document(
        title=report.title,
        prose=report.prose,
        provenance=provenance,
        verdict=report_verdict,
        criteria=compat.criteria,
        findings=compat.findings if show_findings else (),
        sections=blocks,
        requirements=report.requirements(),
        gaps=gaps,
        interactive=interactive,
    )

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = filename_stem or _stem(report.id)
    html_path = output_dir / f"{stem}.html"
    sidecar_path = output_dir / f"{stem}.sidecar.json"
    atomic_write_text(html_path, html)
    write_sidecar(
        sidecar_path,
        sidecar_document(
            report_id=report.id,
            title=report.title,
            verdict=report_verdict,
            criteria=compat.criteria,
            findings=compat.findings,
            unmet=gaps,
            provenance=provenance,
            requirements=[r.statement for r in report.requirements()],
            figure_digest=digest,
        ),
    )
    logger.info(
        "report_generated",
        report=report.id,
        verdict=report_verdict,
        runs=[run.label for run in run_list],
        figures=len(digest),
        gaps=len(gaps),
    )
    return GenerateResult(
        html_path=html_path,
        sidecar_path=sidecar_path,
        verdict=report_verdict,
        criteria=list(compat.criteria),
        findings=list(compat.findings),
        unmet=gaps,
        figure_digest=digest,
    )


# ---------------------------------------------------------------------------
# Verdict and element keys
# ---------------------------------------------------------------------------


def verdict(criteria: Sequence[CriterionResult]) -> Verdict:
    """``"no_criteria"`` if ``criteria`` is empty, else ``"fail"`` if any
    criterion failed, else ``"unevaluable"`` if any was, else ``"pass"``.

    Public, and deliberately: ``results check`` reports the same verdict a
    generated page renders, and this is the one place the precedence below
    is decided. A caller outside this module restating the rule is how the
    CLI and the page would come to disagree about one run -- so the name
    carries no underscore, because it has a consumer that is not free to
    change with it.

    A failure outranks an unevaluable because a measured breach is a
    conclusion and a missing measurement is not; an unevaluable outranks a
    pass for the same reason in reverse -- a report whose evidence never
    arrived must not read as a clean bill of health (see ``criteria.py`` on
    why the third status exists at all).

    **A report declaring no criteria has no verdict: ``"no_criteria"``, never
    a pass.** An empty set contains no failure and no unevaluable, so the
    precedence above would fall through to ``"pass"`` -- a green ACCEPTED
    earned by judging nothing, which is the one verdict this function must
    never invent. Nor is it ``"unevaluable"``: that word means a criterion
    could not be judged, and a report that characterizes by design (the
    rack-validation reports, ``fabricgym.workload_diagnostics``) has nothing
    that failed to be judged (user decision 2026-10-12: never show that word
    for a report without criteria). A harness asserting ``verdict == "pass"``
    is still never told otherwise. Note that the emptiness tested is of the
    *evaluated* criteria: a report whose criteria were all dropped before
    evaluation reads the same way.
    """
    if not criteria:
        return "no_criteria"
    statuses = {result.status for result in criteria}
    if "fail" in statuses:
        return "fail"
    if "unevaluable" in statuses:
        return "unevaluable"
    return "pass"


def _reject_duplicate_keys(report: Report) -> None:
    """Every element key in ``report``, checked for collisions -- raw, and as
    the HTML identifiers they are folded into.

    Checking the raw keys is not enough. ``html.section_anchor`` collapses
    ``_`` to ``-`` and ``_common.plot_element_id`` folds space and slash, so
    two keys differing only in those characters pass a raw comparison and
    then emit one identifier, reintroducing exactly the collision this check
    exists to prevent.

    Each namespace is checked with the sanitiser that actually applies to
    it, rather than one blanket folding of every character any sanitiser
    touches: a chart id never goes through ``section_anchor``, so folding
    ``_`` there would reject a report whose two chart ids differ only by an
    underscore -- which is perfectly legal and renders two distinct element
    ids.
    """
    keys = [report.id]
    sections: list[str] = []
    charts: list[str] = []
    for entry in report.sections:
        keys.append(entry.key)
        sections.append(entry.key)
        if isinstance(entry, Section):
            for chart in entry.charts:
                keys.append(chart.id)
                charts.append(chart.id)
    _reject_unsafe_keys(report.id, [*sections, *charts])
    _reject_collisions(report.id, keys, lambda key: key, "element keys")
    _reject_collisions(report.id, sections, section_anchor, "section anchors")
    _reject_collisions(report.id, charts, plot_element_id, "chart element ids")


_SAFE_KEY = re.compile(r"^[A-Za-z0-9._:/ -]+$")
"""Characters a section key or chart id may use.

Deliberately narrow. A key reaches the page inside an HTML ``id`` and an
``href`` fragment, and ``escape_html`` rewrites ``&``, ``<``, ``>`` and
``"`` on the way: plotly then emits the *escaped* string inside its own
script while ``getElementById`` looks for it, so the chart silently does
not render. ``#`` and ``@`` are excluded for a second reason -- they
separate a digest key's element, row and run parts, and an id containing
one could produce two different elements' entries under one key.

Space and slash are allowed: ``_common.plot_element_id`` folds them to
``-``, and the collision that folding could cause is already rejected.
"""


def _reject_unsafe_keys(report_id: str, keys: Sequence[str]) -> None:
    """Reject keys that cannot survive the trip into an HTML identifier."""
    unsafe = sorted({key for key in keys if not _SAFE_KEY.match(key)})
    if unsafe:
        raise UnsafeElementKeyError(
            f"report {report_id!r} has element keys that cannot be used as HTML "
            f"identifiers: {unsafe}. A key becomes an element id and an href "
            "fragment, so it must match "
            f"{_SAFE_KEY.pattern} -- a chart whose id is escaped on the way into "
            "the page silently does not render."
        )


def _reject_collisions(
    report_id: str, keys: Sequence[str], sanitize: Callable[[str], str], what: str
) -> None:
    """Raise when two of ``keys`` sanitize to one identifier."""
    folded: dict[str, list[str]] = {}
    for key in keys:
        folded.setdefault(sanitize(key), []).append(key)
    collisions = {
        identifier: sorted(set(originals))
        for identifier, originals in folded.items()
        if len(originals) > 1
    }
    if collisions:
        detail = "; ".join(
            f"{identifier!r} from {originals}"
            for identifier, originals in sorted(collisions.items())
        )
        raise DuplicateElementKeyError(
            f"report {report_id!r} produces colliding {what}: {detail}. "
            "An element key becomes an HTML element id, a nav anchor and a "
            "sidecar digest key, so two elements cannot share one."
        )


def _stem(report_id: str) -> str:
    """``report_id`` as a filename stem, safe on every platform."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", report_id).replace(".", "-").strip("-") or "report"


# ---------------------------------------------------------------------------
# Statuses
# ---------------------------------------------------------------------------


class _StatusIndex:
    """``check()``'s element statuses, looked up by (key, run).

    An element with no requirements produces no status at all -- there was
    no claim to classify -- and that reads as "render", which is what it
    means. An element classified once over the whole run set is broadcast to
    every run's lookup, because a per-fabric item still needs the verdict
    that applies to it.
    """

    def __init__(self, statuses: Sequence[ElementStatus]) -> None:
        self._by_key: dict[str, list[ElementStatus]] = {}
        for status in statuses:
            self._by_key.setdefault(status.key, []).append(status)

    def get(self, key: str, run: str | None) -> ElementStatus | None:
        candidates = self.all_for(key)
        if run is not None:
            return _worst([s for s in candidates if s.run in (run, None)])
        return _worst(candidates)

    def all_for(self, key: str) -> list[ElementStatus]:
        """Every status filed under ``key``, per run or not.

        Exposed because a section has to know *whether* its statuses are
        per run before it can decide between collapsing itself and pushing
        one note down onto a single fabric's items.
        """
        return self._by_key.get(key, [])

    def is_per_run(self, key: str) -> bool:
        return any(status.run is not None for status in self.all_for(key))


def _worst(statuses: Sequence[ElementStatus]) -> ElementStatus | None:
    """One status for a slot: a finding first, then any gap, else render.

    Mirrors ``resolve._classify``'s precedence, and exists for the case
    ``check()`` cannot fold on its own: a chart rendered once over the run
    set whose requirements were nonetheless evaluated per run (``per_run``
    scope) has several statuses and one slot. A finding wins because it is
    the truer statement about the slot; otherwise a gap wins, because a
    chart that renders for one run and not another has not rendered.
    """
    if not statuses:
        return None
    for status in statuses:
        if status.status == "finding":
            return status
    for status in statuses:
        if status.status == "unmet":
            return status
    return statuses[0]


# ---------------------------------------------------------------------------
# Frames and colors
# ---------------------------------------------------------------------------


@dataclass
class _ColorMaps:
    """The two stable color maps the ported report pins its series with."""

    fabric: dict[str, str]
    interface: dict[str, str]

    def for_spec(self, spec: ChartSpec) -> dict[str, str] | None:
        color_by = getattr(spec, "color_by", None)
        if color_by == "fabric":
            return self.fabric
        if color_by == "interface":
            return self.interface
        return None


@dataclass
class _FrameCache:
    """Every (run, binding, kind) frame generation needs, resolved once.

    Goes through ``resolve.resolve_binding`` -- the path ``check()`` judged
    these same bindings on -- with the same merged registry and the same
    per-run eligible source list, so the frame a chart is drawn from is the
    frame its requirements were checked against.

    A builder that raises cannot reach here: ``check()`` already built every
    needed binding and turned any failure into a refusal, which is raised
    before generation resolves anything. A raise would still be caught, as
    a gap on the element, rather than losing the whole report.
    """

    source_registry: SourceRegistry
    role_registry: RoleRegistry
    sources_by_run: dict[str, list[str]]
    runs: Sequence[StoredRun] = ()
    """Every run of the report, for ``run_set`` sources."""
    _cache: dict[tuple[str, str, BindingKind], pd.DataFrame | None] = field(default_factory=dict)

    def is_run_set(self, binding: str, kind: BindingKind) -> bool:
        return self._run_set_spec(binding, kind) is not None

    def _run_set_spec(self, binding: str, kind: BindingKind) -> SourceSpec | None:
        return run_set_spec(
            binding, kind, source_registry=self.source_registry, role_registry=self.role_registry
        )

    def frame(self, run: StoredRun, binding: str, kind: BindingKind) -> pd.DataFrame | None:
        spec = self._run_set_spec(binding, kind)
        if spec is not None:
            return self._run_set_frame(spec, binding, kind)
        key = (run.label, binding, kind)
        if key not in self._cache:
            try:
                frame, _violations = resolve_binding(
                    binding,
                    run,
                    kind=kind,
                    source_registry=self.source_registry,
                    role_registry=self.role_registry,
                    sources=self.sources_by_run.get(run.label),
                )
            except Exception as exc:
                logger.error(
                    "report_binding_failed", binding=binding, run=run.label, error=str(exc)
                )
                frame = None
            self._cache[key] = frame
        return self._cache[key]

    def _run_set_frame(
        self, spec: SourceSpec, binding: str, kind: BindingKind
    ) -> pd.DataFrame | None:
        key = (RUN_SET_LABEL, binding, kind)
        if key not in self._cache:
            try:
                resolved = build_run_set(
                    spec,
                    self.runs,
                    sources_by_run=self.sources_by_run,
                    per_run=lambda run, name: self.frame(run, name, "source"),
                )
                frame = resolved.frame
            except Exception as exc:
                logger.error(
                    "report_binding_failed", binding=binding, run="run set", error=str(exc)
                )
                frame = None
            self._cache[key] = frame
        return self._cache[key]


def _binding_kind(spec: ChartSpec) -> BindingKind:
    """Which registry the chart's binding names, read off the spec.

    Never guessed from the name: a source and a role may share a stem.
    """
    return "role" if spec.role else "source"


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------


def _section_block(
    entry: Section | WorkloadSlot,
    runs: Sequence[StoredRun],
    statuses: _StatusIndex,
    frames: _FrameCache,
    colors: _ColorMaps,
    digest: dict[str, dict],
    gaps: list[ElementStatus],
    show_findings: bool = True,
) -> SectionBlock | None:
    """The section's block, or ``None`` when ``show_findings`` is off and
    findings stood in for all of it."""
    if isinstance(entry, WorkloadSlot):
        return _slot_block(entry, runs, digest)

    stated, notes = _section_notes(entry, runs, statuses)
    if not show_findings:
        if stated is not None and stated.status == "finding":
            return None
        hidden = {label for label, note in notes.items() if note.status == "finding"}
        runs = [run for run in runs if run.label not in hidden]
    if stated is not None:
        # A section-scoped statement replaces the body: one note line,
        # rather than a section of identical placeholders.
        return SectionBlock(
            key=entry.key,
            title=entry.title,
            per_fabric=entry.per_fabric,
            collapsible=entry.collapsible,
            message=stated.message,
        )

    slots: list[Block | None] = []
    for chart in entry.charts:
        if entry.per_fabric:
            slots.extend(
                _chart_block(
                    chart,
                    [run],
                    run.label,
                    statuses,
                    frames,
                    colors,
                    digest,
                    gaps,
                    note=notes[run.label].message if run.label in notes else "",
                    show_findings=show_findings,
                )
                for run in runs
            )
        else:
            slots.append(
                _chart_block(
                    chart,
                    runs,
                    None,
                    statuses,
                    frames,
                    colors,
                    digest,
                    gaps,
                    show_findings=show_findings,
                )
            )
    charts = [slot for slot in slots if slot is not None]
    if not charts and entry.charts:
        return None
    return SectionBlock(
        key=entry.key,
        title=entry.title,
        per_fabric=entry.per_fabric,
        collapsible=entry.collapsible,
        charts=charts,
    )


def _section_notes(
    section: Section, runs: Sequence[StoredRun], statuses: _StatusIndex
) -> tuple[ElementStatus | None, dict[str, ElementStatus]]:
    """A section-scoped statement: one for the whole section, or one per run.

    A section-scoped requirement can be evaluated per run (``per_run``
    scope), and then a per-fabric section must degrade *per fabric*: the
    motivating case is a comparison where one fabric is single-tier and has
    no uplinks to show, which must not cost its multi-tier neighbour its
    charts. Collapsing the whole section is right only when every fabric is
    excluded -- which is exactly the rule the ported report applies (it
    collapses such a section to one note line only when *all* loaders are
    single-tier, and otherwise annotates the individual fabrics).

    A section rendered once over the run set (``per_fabric=False``) has no
    per-fabric slot to push a note into, so any run's gap collapses it: the
    claim it renders is about the whole set.
    """
    candidates = statuses.all_for(section.key)
    if not candidates:
        return None, {}
    if not statuses.is_per_run(section.key) or not section.per_fabric:
        status = _worst(candidates)
        if status is not None and status.status in ("unmet", "finding"):
            return status, {}
        return None, {}
    notes: dict[str, ElementStatus] = {}
    for run in runs:
        status = statuses.get(section.key, run.label)
        if status is not None and status.status in ("unmet", "finding"):
            notes[run.label] = status
    if runs and len(notes) == len(runs):
        return next(iter(notes.values())), {}
    return None, notes


def _slot_block(
    slot: WorkloadSlot, runs: Sequence[StoredRun], digest: dict[str, dict]
) -> SectionBlock:
    """A workload plugin's own diagnostics, resolved from the runs themselves.

    The slot declares no charts -- they are whatever the workload the runs
    actually used publishes -- so this asks the workload registry, with zero
    per-plugin code here. Nothing published means the slot states its
    placeholder rather than rendering an empty section.
    """
    built = build_plugin_diagnostic_figs(
        [run.manifest for run in runs], [run.loader for run in runs]
    )
    charts: list[Block] = []
    for fabric, figs in built:
        for fig_id, title, _kind, fig in figs:
            charts.append(ChartBlock(id=fig_id, heading=f"{fabric}: {title}", fig=fig))
            _record_digest(digest, fig_id, fig)
    if not charts:
        return SectionBlock(key=slot.key, title=slot.title, message=slot.placeholder)
    return SectionBlock(key=slot.key, title=slot.title, charts=charts)


def _chart_block(
    entry: Chart,
    runs: Sequence[StoredRun],
    run_label: str | None,
    statuses: _StatusIndex,
    frames: _FrameCache,
    colors: _ColorMaps,
    digest: dict[str, dict],
    gaps: list[ElementStatus],
    note: str = "",
    show_findings: bool = True,
) -> Block | None:
    """One chart slot: a figure, or the message that stands in its place;
    ``None`` when that message is a finding and ``show_findings`` is off.

    ``note`` is a statement its *section* made about this one fabric (see
    ``_section_notes``); it stands in for the chart when the chart itself
    has nothing more specific to say, and it is already a gap on the
    section.
    """
    block = ChartBlock(
        id=entry.id,
        heading=entry.heading,
        what=entry.what,
        why=entry.why,
        run=run_label,
    )
    status = statuses.get(entry.id, run_label)
    if status is not None and status.status == "finding" and not show_findings:
        return None
    if status is not None and status.status in ("unmet", "finding"):
        # `message` is `unmet_messages[0]`: the most diagnostic reason, not
        # whichever requirement happened to be emitted first.
        return replace(block, message=status.message)
    if note:
        # Only now: a chart that has something specific to say about itself
        # says it, and its section's general statement is the fallback. The
        # section note is broadcast to every chart in the section, so
        # letting it win would replace the one reason that names this chart
        # with a sentence that names none of them -- and the same
        # most-diagnostic-first rule that orders `unmet_messages` applies
        # between an element and its section, not just within an element.
        return replace(block, message=note)

    if isinstance(entry.chart, ExpandableTableSpec):
        # Not one figure, so not `render_chart`'s to build: a summary table
        # plus one detail figure per expandable row.
        return _table_block(entry, runs, run_label, frames, digest, gaps)

    fig, reason = _figure(entry, runs, frames, colors)
    if fig is None:
        gaps.append(
            ElementStatus(
                key=entry.id,
                run=run_label,
                status="unmet",
                message=reason,
                unmet_messages=(reason,),
            )
        )
        return replace(block, message=reason)
    _record_digest(digest, f"{entry.id}@{run_label}" if run_label else entry.id, fig)
    if isinstance(entry.chart, TableSpec):
        # Drawn as an HTML table; the figure above is still what the digest
        # fingerprints (docs/site/contributing/design/reporting.md#tables).
        spec = entry.chart
        frame = _combined_frame(spec.binding, _binding_kind(spec), runs, frames)
        assert frame is not None  # a figure was drawn from it
        return DataTableBlock(
            id=entry.id,
            heading=entry.heading,
            what=entry.what,
            why=entry.why,
            run=run_label,
            cells=table_cells(spec, frame),
            placeholder=entry.placeholder_for(spec.binding),
        )
    return replace(block, fig=fig)


def _table_block(
    entry: Chart,
    runs: Sequence[StoredRun],
    run_label: str | None,
    frames: _FrameCache,
    digest: dict[str, dict],
    gaps: list[ElementStatus],
) -> TableBlock:
    """An expandable table: one summary row per key, each with its detail figure.

    Both of the spec's bindings -- its own summary source and its nested
    ``detail`` spec's -- are asked of the same resolution path every other
    chart goes through, so neither is built twice or built differently.
    Derivation already attributed each side's columns to the right binding,
    so nothing here re-derives which columns belong to which table.

    A table with no rows renders its placeholder under the header row (what
    the ported report does) and is recorded as a gap. A single *row* with no
    detail figure is not a gap: the row is real, the sweep did run that
    size, and only its distribution is missing -- which its expansion says.

    Placeholders resolve per binding (docs/site/contributing/design/reporting.md#authoring): the no-rows message and the
    gap use the summary binding's placeholder, ``entry.placeholder_for(spec.binding)``,
    while a row with no detail figure uses the detail binding's,
    ``entry.placeholder_for(spec.detail.binding)`` -- matching the
    detail-binding requirement ``derive_requirements`` emits.
    """
    spec = entry.chart
    assert isinstance(spec, ExpandableTableSpec)  # guarded by the caller
    placeholder = entry.placeholder_for(spec.binding)
    detail_placeholder = entry.placeholder_for(spec.detail.binding)
    block = TableBlock(
        id=entry.id,
        heading=entry.heading,
        what=entry.what,
        why=entry.why,
        run=run_label,
        column_labels=[column.label for column in spec.columns],
        placeholder=placeholder,
    )
    summary = _combined_frame(spec.binding, _binding_kind(spec), runs, frames)
    detail = _combined_frame(spec.detail.binding, _binding_kind(spec.detail), runs, frames)
    rows: list[TableRow] = []
    if summary is not None and spec.row_key_column in summary.columns:
        for key in sorted(summary[spec.row_key_column].dropna().unique()):
            first = summary[summary[spec.row_key_column] == key].iloc[0]
            cells = [_fmt_cell(first.get(column.col), column.format) for column in spec.columns]
            fig = _detail_figure(spec, detail, key, entry.id)
            if fig is not None:
                _record_digest(digest, _row_digest_key(entry.id, key, run_label), fig)
            rows.append(
                TableRow(
                    cells=cells, fig=fig, placeholder="" if fig is not None else detail_placeholder
                )
            )
    if not rows:
        logger.warning("report_expandable_table_empty", chart=entry.id, run=run_label)
        gaps.append(
            ElementStatus(
                key=entry.id,
                run=run_label,
                status="unmet",
                message=placeholder,
                unmet_messages=(placeholder,),
            )
        )
    return replace(block, rows=rows)


def _detail_figure(
    spec: ExpandableTableSpec, detail: pd.DataFrame | None, key: object, chart_id: str
) -> go.Figure | None:
    """One row's detail figure: ``spec.detail``, filtered to that row's key.

    The filter goes on ``detail_filter_column``, which names a column of the
    *detail* table rather than the summary -- the reading ``derive`` already
    encodes by attributing that column to the detail binding.
    """
    if detail is None:
        return None
    detail_spec = spec.detail.model_copy(
        update={
            "where": {
                **(spec.detail.where or {}),
                spec.detail_filter_column: _filter_value(key),
            }
        }
    )
    try:
        fig = render_chart(detail_spec, detail)
    except ChartRenderError as exc:
        logger.error("report_expandable_detail_failed", chart=chart_id, error=str(exc))
        return None
    # No trace means the filter matched no detail row: a swept size nobody
    # sampled, which the row states rather than pretending to plot.
    return fig if fig.data else None


def _filter_value(key: object) -> object:
    """A row key as a value the detail spec's ``where`` can compare against.

    Numeric keys are floated, because the summary and detail tables may
    store one message size as ``int64`` and ``float64`` respectively and
    ``==`` across those is only reliable via the float. A non-numeric key
    is passed through rather than raising -- nothing says a row key has to
    be a number.
    """
    raw = key.item() if isinstance(key, np.generic) else key
    if isinstance(raw, bool):
        return raw
    try:
        return float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return raw


def _row_digest_key(chart_id: str, key: object, run_label: str | None) -> str:
    """A detail figure's digest key: its row's *value*, never its position.

    A position would silently re-point at a different row the moment a
    message size is added to the sweep, which is exactly the regression the
    digest exists to catch.
    """
    text = _row_key_text(key)
    return f"{chart_id}#{text}@{run_label}" if run_label else f"{chart_id}#{text}"


def _row_key_text(key: object) -> str:
    raw = key.item() if isinstance(key, np.generic) else key
    if isinstance(raw, bool):
        return str(raw)
    if isinstance(raw, (int, float)):
        return f"{raw:g}"
    return str(raw)


def _fmt_cell(value: object, format_spec: str | None) -> str:
    """One summary cell, formatted by its column's format spec.

    Ported unchanged from the report being ported, em dash and all: a null
    reads as an em dash, and a value a format spec cannot be applied to
    falls back to its plain text rather than failing the whole table.
    """
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "—"
    if format_spec:
        try:
            return format(float(value), format_spec)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            pass
    return str(value)


def _combined_frame(
    binding: str, kind: BindingKind, runs: Sequence[StoredRun], frames: _FrameCache
) -> pd.DataFrame | None:
    """One binding's frame over ``runs``, concatenated.

    For a single run that is just that run's frame -- the same shape the
    ported report builds, where a per-fabric section simply passes one run.
    """
    if runs and frames.is_run_set(binding, kind):
        # One frame over the report's whole run set: never one copy per run.
        frame = frames.frame(runs[0], binding, kind)
        return None if frame is None or frame.empty else frame
    built = [frames.frame(run, binding, kind) for run in runs]
    usable = [frame for frame in built if frame is not None and not frame.empty]
    if not usable:
        return None
    return pd.concat(usable, ignore_index=True) if len(usable) > 1 else usable[0]


def _record_digest(digest: dict[str, dict], key: str, fig: go.Figure) -> None:
    """File one figure's fingerprint under ``key``, refusing to overwrite.

    Every figure the report draws is recorded through here -- charts, an
    expandable table's per-row detail figures, and a workload slot's plugin
    diagnostics. The last of those is the reason the guard exists: a
    plugin's figure ids are resolved from the installed plugin at generate
    time, so they cannot be checked up front with the report's own element
    keys, and a collision would silently merge two figures into one digest
    entry -- leaving the parity gate comparing one figure twice and never
    noticing the other changed.
    """
    if key in digest:
        raise DuplicateElementKeyError(
            f"two figures resolved to one digest key {key!r}; a figure id must "
            "identify exactly one figure, or a parity comparison silently drops one"
        )
    digest[key] = figure_digest(fig)


def _figure(
    entry: Chart,
    runs: Sequence[StoredRun],
    frames: _FrameCache,
    colors: _ColorMaps,
) -> tuple[go.Figure | None, str]:
    """``entry``'s figure over ``runs``, or the reason there isn't one."""
    spec = entry.chart
    frame = _combined_frame(spec.binding, _binding_kind(spec), runs, frames)
    if frame is None:
        # `check()` normally classifies this as unmet first; reachable when a
        # chart declares no requirements at all to be classified by.
        return None, entry.placeholder_for(spec.binding)
    try:
        fig = render_chart(spec, frame, color_map=colors.for_spec(spec))
    except ChartRenderError as exc:
        logger.error("report_chart_render_failed", chart=entry.id, error=str(exc))
        return None, str(exc)
    if not fig.data:
        # The `where` filter emptied a frame `check()` judged available, so
        # the chart rendered and shows nothing. That is a gap whatever the
        # frame's shape said.
        logger.warning("report_chart_empty_after_filter", chart=entry.id)
        return None, entry.placeholder_for(spec.binding)
    return fig, ""


__all__ = [
    "DuplicateElementKeyError",
    "UnsafeElementKeyError",
    "GenerateResult",
    "ReportRefused",
    "generate",
]
