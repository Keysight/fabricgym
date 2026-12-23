"""generate(): section order, degradation rendering, verdict, refusal."""

import pytest

from fabricgym._domain.visualization import CdfSpec

pytestmark = pytest.mark.unit


def test_generated_html_carries_the_six_ordered_parts(sample_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    res = generate(MINIMAL_REPORT, [sample_run], output_dir=tmp_path)
    html = res.html_path.read_text()
    for marker in ('id="provenance"', 'id="acceptance"', 'id="coverage"'):
        assert marker in html
    assert html.index('id="provenance"') < html.index('id="acceptance"')
    assert html.index('id="acceptance"') < html.index('id="coverage"')


def test_refusal_raises_and_lists_every_reason(single_size_run, tmp_path):
    from fabricgym._reporting.generate import ReportRefused, generate
    from tests.unit.reporting.fixtures_reports import SWEEP_REQUIRING_REPORT

    with pytest.raises(ReportRefused) as exc:
        generate(SWEEP_REQUIRING_REPORT, [single_size_run], output_dir=tmp_path)
    assert "message_size" in str(exc.value)


def test_a_finding_renders_its_result_and_is_absent_from_coverage_gaps(quiet_buffer_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import BUFFER_REPORT

    res = generate(BUFFER_REPORT, [quiet_buffer_run], output_dir=tmp_path)
    assert [f.status for f in res.findings] == ["finding"]
    assert res.unmet == []
    html = res.html_path.read_text()
    assert "full buffer headroom" in html.lower()


def test_verdict_is_fail_when_any_criterion_fails(paused_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import PAUSE_REPORT

    res = generate(PAUSE_REPORT, [paused_run], output_dir=tmp_path)
    assert res.verdict == "fail"


def test_unevaluable_criteria_do_not_make_the_verdict_fail(no_pfc_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import PAUSE_REPORT

    res = generate(PAUSE_REPORT, [no_pfc_run], output_dir=tmp_path)
    assert res.verdict == "unevaluable"


# ---------------------------------------------------------------------------
# The rest of the produces list: paths, parts, and the six carried items
# ---------------------------------------------------------------------------


def test_both_paths_are_written_alongside_each_other(sample_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    res = generate(MINIMAL_REPORT, [sample_run], output_dir=tmp_path)
    assert res.html_path.exists() and res.html_path.suffix == ".html"
    assert res.sidecar_path.exists() and res.sidecar_path.suffix == ".json"
    assert res.sidecar_path.parent == res.html_path.parent == tmp_path


def test_output_dir_is_created_when_absent(sample_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    target = tmp_path / "nested" / "out"
    res = generate(MINIMAL_REPORT, [sample_run], output_dir=target)
    assert res.html_path.parent == target


def test_a_rendered_chart_embeds_a_figure_and_its_talking_point(sample_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    res = generate(MINIMAL_REPORT, [sample_run], output_dir=tmp_path)
    html = res.html_path.read_text()
    assert 'class="plotly-graph-div"' in html
    assert "Ingress Rate" in html
    assert "<b>What:</b>" in html and "<b>Why:</b>" in html
    assert res.unmet == [] and res.findings == []


def test_prose_and_section_titles_render_between_the_anchors(sample_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    res = generate(MINIMAL_REPORT, [sample_run], output_dir=tmp_path)
    html = res.html_path.read_text()
    assert 'id="prose"' in html
    assert "Primary Performance Trends" in html
    assert html.index('id="prose"') > html.index('id="provenance"')
    assert html.index('id="prose"') < html.index('id="acceptance"')
    # Sections sit between the acceptance summary and the coverage section.
    assert html.index('id="section-performance"') > html.index('id="acceptance"')
    assert html.index('id="section-performance"') < html.index('id="coverage"')


def test_provenance_renders_only_the_fields_the_manifest_carries(bare_manifest_run, tmp_path):
    """No manifest is required to carry a tool version or a git sha -- every
    stored run in this repo has `git_sha: null` -- so provenance states what
    it read and says "unknown" rather than promising a field."""
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    res = generate(MINIMAL_REPORT, [bare_manifest_run], output_dir=tmp_path)
    html = res.html_path.read_text()
    assert 'id="provenance"' in html
    assert "clos-8h" in html
    assert "None" not in html.split('id="prose"')[0].split('id="provenance"')[1]


def test_provenance_reads_a_missing_tool_version_as_unknown(sample_manifest, write_run):
    """A manifest whose `environment` carries no `fabricgym_version` shows
    the version as "unknown" rather than as `None` or an empty cell."""
    from fabricgym._reporting.resolve import StoredRun
    from fabricgym._reporting.sidecar import read_provenance

    sample_manifest["environment"] = {"python_version": "3.12.3"}
    run = StoredRun.from_dir(write_run(sample_manifest, name="no-version-field"))
    provenance = read_provenance(run)
    assert provenance.tool_version == "unknown"
    assert provenance.python_version == "3.12.3"


def test_duplicate_chart_ids_raise_rather_than_being_disambiguated(sample_run, tmp_path):
    """A chart id becomes an HTML element id, a nav anchor and a sidecar
    digest key. Renaming one silently would break the anchor the author
    wrote and the key a caller asserts on, so this is an authoring conflict
    with no safe default."""
    from fabricgym._reporting.generate import DuplicateElementKeyError, generate
    from tests.unit.reporting.fixtures_reports import DUPLICATE_ID_REPORT

    with pytest.raises(DuplicateElementKeyError) as exc:
        generate(DUPLICATE_ID_REPORT, [sample_run], output_dir=tmp_path)
    assert "eff-bw" in str(exc.value)


def test_a_section_key_colliding_with_a_chart_id_also_raises(sample_run, tmp_path):
    """`check()` keys its per-element outcomes by this one namespace, so a
    collision between a section and a chart silently merges their
    classifications."""
    from fabricgym._reporting.generate import DuplicateElementKeyError, generate
    from fabricgym._reporting.report import Report, Section
    from tests.unit.reporting.fixtures_reports import bandwidth_chart

    report = Report(
        id="test.collide",
        title="T",
        sections=[
            Section(key="eff-bw", title="S", per_fabric=False, charts=[bandwidth_chart()]),
        ],
    )
    with pytest.raises(DuplicateElementKeyError):
        generate(report, [sample_run], output_dir=tmp_path)


def test_two_section_keys_the_anchor_sanitiser_folds_together_are_rejected(sample_run, tmp_path):
    """`section_anchor` collapses `_` to `-`, so two keys that differ only
    there pass a raw-key check and then emit one anchor -- reintroducing the
    collision the check exists to prevent."""
    from fabricgym._reporting.generate import DuplicateElementKeyError, generate
    from fabricgym._reporting.report import Report, Section
    from tests.unit.reporting.fixtures_reports import bandwidth_chart

    report = Report(
        id="test.anchors",
        title="T",
        sections=[
            Section(key="perf_trends", title="A", per_fabric=False, charts=[bandwidth_chart()]),
            Section(
                key="perf-trends",
                title="B",
                per_fabric=False,
                charts=[bandwidth_chart(id="other")],
            ),
        ],
    )
    with pytest.raises(DuplicateElementKeyError) as exc:
        generate(report, [sample_run], output_dir=tmp_path)
    assert "section-perf-trends" in str(exc.value)


def test_two_chart_ids_the_element_id_sanitiser_folds_together_are_rejected(sample_run, tmp_path):
    """The same hole on the chart side: a chart id becomes a plot element id
    with spaces and slashes folded to `-`."""
    from fabricgym._reporting.generate import DuplicateElementKeyError, generate
    from fabricgym._reporting.report import Report, Section
    from tests.unit.reporting.fixtures_reports import bandwidth_chart

    report = Report(
        id="test.plot-ids",
        title="T",
        sections=[
            Section(
                key="perf",
                title="A",
                per_fabric=False,
                charts=[bandwidth_chart(id="eff bw"), bandwidth_chart(id="eff/bw")],
            )
        ],
    )
    with pytest.raises(DuplicateElementKeyError) as exc:
        generate(report, [sample_run], output_dir=tmp_path)
    assert "plot-eff-bw" in str(exc.value)


def test_section_keys_differing_only_by_underscore_are_still_allowed_for_charts(
    sample_run, tmp_path
):
    """Chart ids do not go through the anchor sanitiser, so folding `_` there
    would reject a legal report. Each namespace is checked with its own
    sanitiser, not one blanket rule."""
    from fabricgym._reporting.generate import generate
    from fabricgym._reporting.report import Report, Section
    from tests.unit.reporting.fixtures_reports import bandwidth_chart

    report = Report(
        id="test.legal",
        title="T",
        sections=[
            Section(
                key="perf",
                title="A",
                per_fabric=False,
                charts=[bandwidth_chart(id="eff_bw"), bandwidth_chart(id="eff-bw")],
            )
        ],
    )
    res = generate(report, [sample_run], output_dir=tmp_path)
    assert sorted(res.figure_digest) == ["eff-bw", "eff_bw"]


def _heatmap_report():
    from fabricgym._domain.visualization import HeatmapSpec
    from fabricgym._reporting.report import Chart, Report, Section

    return Report(
        id="test.heatmap",
        title="T",
        sections=[
            Section(
                key="latency",
                title="Per-QP Latency",
                per_fabric=False,
                charts=[
                    Chart(
                        id="qp-latency",
                        chart=HeatmapSpec(
                            title="Avg Latency per QP",
                            source="t.grid",
                            row="rank",
                            col="peer",
                            value="latency_ns",
                        ),
                    )
                ],
            )
        ],
    )


def test_a_heatmaps_values_reach_the_digest_through_generate(sample_run, tmp_path):
    """End to end, the path the port's parity gate runs: two heatmaps over
    one rank grid whose latencies differ must not produce one digest. `x`
    and `y` are the axis labels here; `z` is every number a reader sees."""
    import pandas as pd

    from fabricgym._reporting.generate import generate
    from fabricgym._reporting.sources import SourceSpec

    def digest_for(latencies):
        grid = SourceSpec(
            name="t.grid",
            builder=lambda _loader: pd.DataFrame(
                {
                    "rank": ["q0", "q0", "q1", "q1"],
                    "peer": ["r0", "r1", "r0", "r1"],
                    "latency_ns": latencies,
                }
            ),
        )
        res = generate(
            _heatmap_report(),
            [sample_run],
            output_dir=tmp_path,
            extra_sources=[grid],
        )
        return res.figure_digest["qp-latency"]

    baseline = digest_for([10.0, 20.0, 30.0, 40.0])
    changed = digest_for([90.0, 20.0, 30.0, 40.0])

    assert baseline["kinds"] == ["heatmap"]
    # Identical grid: same axis labels, same point count, same endpoints.
    for key in ("traces", "points", "first", "last", "kinds"):
        assert baseline[key] == changed[key]
    assert baseline["first"] == [["r0", "q0"]]
    # Only z moved, and that is what the gate has to see.
    assert baseline["checksums"] != changed["checksums"]
    assert digest_for([10.0, 20.0, 30.0, 40.0]) == baseline


def test_a_combined_chart_concatenates_every_runs_frame(multi_tier_run, single_tier_run, tmp_path):
    """The shape of the flagship's primary sections and its whole
    comparison story: one chart over every fabric's rows at once. Plotting
    only the first run's frame would still render a plausible chart, which
    is why this needs asserting on the trace and point counts rather than
    on the chart being present."""
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    res = generate(MINIMAL_REPORT, [multi_tier_run, single_tier_run], output_dir=tmp_path)
    digest = res.figure_digest["eff-bw"]
    # One trace per fabric (the chart colours by fabric), two rate samples
    # each -- not one trace of two, which is what the first run alone gives.
    assert digest["traces"] == 2
    assert digest["points"] == [2, 2]
    assert digest["kinds"] == ["scatter", "scatter"]
    # And exactly one chart, rendered once over the run set.
    assert res.html_path.read_text().count('class="plotly-graph-div"') == 1
    assert list(res.figure_digest) == ["eff-bw"]


def test_a_charts_own_reason_outranks_its_sections_general_one(
    multi_tier_run, single_tier_run, tmp_path
):
    """A section note is broadcast to every chart in the section, so letting
    it win would replace the one reason that names this chart with a
    sentence that names none of them -- the same most-diagnostic-first rule
    that orders `unmet_messages` within an element."""
    from fabricgym._reporting.generate import generate
    from fabricgym._reporting.report import Chart, Report, Section
    from fabricgym._reporting.requirements import Outcome, custom, topology_tiers
    from tests.unit.reporting.fixtures_reports import bandwidth_chart

    def needs_a_spine(loader) -> Outcome:
        if loader.is_single_tier() is True:
            return Outcome("unmet", "Uplink telemetry needs a spine tier to observe.")
        return Outcome("satisfied")

    base = bandwidth_chart()
    report = Report(
        id="test.two-notes",
        title="T",
        sections=[
            Section(
                key="uplinks",
                title="Fabric Uplink Utilization",
                per_fabric=True,
                requires=[topology_tiers(2, scope="per_run", quantifier="all", unknown="unmet")],
                charts=[
                    Chart(
                        id=base.id,
                        chart=base.chart,
                        requires=[
                            custom(
                                "uplink telemetry needs a spine tier",
                                needs_a_spine,
                                scope="chart",
                                unknown="satisfied",
                                kind="run",
                            )
                        ],
                    )
                ],
            )
        ],
    )
    res = generate(report, [multi_tier_run, single_tier_run], output_dir=tmp_path)
    html = res.html_path.read_text()
    body = html[html.index('id="section-uplinks"') : html.index('id="coverage"')]
    # The excluded fabric's slot carries the chart's own reason...
    assert "needs a spine tier to observe" in body
    # ...and not the section's general one, which names no chart.
    assert "fabric is single-tier" not in body
    # Neither reason is lost: both are gaps, keyed to what declared them.
    gaps = {(status.key, status.message) for status in res.unmet}
    assert ("eff-bw", "Uplink telemetry needs a spine tier to observe.") in gaps
    assert any(key == "uplinks" and "single-tier" in message for key, message in gaps)
    # The other fabric still renders.
    assert list(res.figure_digest) == ["eff-bw@clos-8h"]


def test_the_verdict_prefers_a_failure_over_an_unevaluable_criterion(
    paused_run, no_pfc_run, tmp_path
):
    """One run measured pause frames and failed; the other recorded no
    PFC counters at all. A measured breach is a conclusion and a
    missing measurement is not, so the report has failed."""
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import PAUSE_REPORT

    res = generate(PAUSE_REPORT, [paused_run, no_pfc_run], output_dir=tmp_path)
    assert sorted(result.status for result in res.criteria) == ["fail", "unevaluable"]
    assert res.verdict == "fail"


def test_the_nav_links_to_every_anchor_the_page_emits(sample_run, tmp_path):
    """The six parts' anchors exist so the nav can point at them -- it is the
    one consumer that gives them their purpose."""
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    html = generate(MINIMAL_REPORT, [sample_run], output_dir=tmp_path).html_path.read_text()
    nav = html[
        html.index('<div class="nav">') : html.index("</div>", html.index('<div class="nav">'))
    ]
    for anchor in ("provenance", "prose", "acceptance", "section-performance", "coverage"):
        assert f'href="#{anchor}"' in nav, f"nav does not link to #{anchor}"
        assert f'id="{anchor}"' in html
    assert "Primary Performance Trends" in nav


def test_the_page_carries_open_graph_tags_for_link_previews(sample_run, tmp_path):
    """Inert in the browser, but a report gets pasted into chat."""
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    html = generate(MINIMAL_REPORT, [sample_run], output_dir=tmp_path).html_path.read_text()
    assert '<meta property="og:type" content="website" />' in html
    assert '<meta property="og:title" content="Minimal Report" />' in html
    assert 'property="og:description"' in html
    assert "1 fabric(s): clos-8h" in html


def test_a_null_summary_cell_renders_an_em_dash(sample_run, tmp_path):
    """The visible text a reader sees for a missing cell."""
    from fabricgym._domain.visualization import TableColumnSpec
    from fabricgym._reporting.generate import generate

    report = _keyed_table_report(columns=[TableColumnSpec(col="empty", label="Unmeasured")])
    html = generate(
        report,
        [sample_run],
        output_dir=tmp_path,
        extra_sources=_keyed_sources([1.0], [1.0]),
    ).html_path.read_text()
    assert '<span class="er-cell">—</span>' in html


def test_a_row_with_no_detail_uses_the_detail_bindings_placeholder(sample_run, tmp_path):
    """A row's own binding is its `detail` spec, not the table's summary
    binding: the table-level placeholder (no `empty` on the summary handle,
    no `Chart(placeholder=...)`) must not leak into a row whose own detail
    binding declares its own `empty` text -- and that text must be the same
    one `derive_requirements` puts in the detail binding's requirement, so
    `check()` and the render agree (docs/site/contributing/design/reporting.md#authoring)."""
    import pandas as pd

    from fabricgym._domain.visualization import ExpandableTableSpec, TableColumnSpec
    from fabricgym._reporting.generate import generate
    from fabricgym._reporting.handles import source_handle
    from fabricgym._reporting.report import Chart, Report, Section, derive_requirements
    from fabricgym._reporting.sources import SourceSpec

    summary = source_handle("test.row_placeholder.summary", ["message_size", "value"])
    detail = source_handle(
        "test.row_placeholder.detail", ["message_size", "value"], empty="Detail text."
    )

    summary_source = SourceSpec(
        name=str(summary),
        builder=lambda _loader: pd.DataFrame({"message_size": [1, 2], "value": [10, 20]}),
    )
    detail_source = SourceSpec(
        name=str(detail),
        # Only size 1 has any detail rows; size 2's row has none.
        builder=lambda _loader: pd.DataFrame({"message_size": [1], "value": [10]}),
    )

    spec = ExpandableTableSpec(
        title="Table",
        source=summary,
        row_key_column="message_size",
        detail_filter_column="message_size",
        columns=[TableColumnSpec(col="value", label="Value")],
        detail=CdfSpec(title="Detail", source=detail, columns=["value"], x_axis="value"),
    )
    chart = Chart(id="tbl", chart=spec)
    report = Report(
        id="test.row-placeholder",
        title="T",
        sections=[Section(key="s", title="S", per_fabric=False, charts=[chart])],
    )

    html = generate(
        report,
        [sample_run],
        output_dir=tmp_path,
        extra_sources=[summary_source, detail_source],
    ).html_path.read_text()

    assert "Detail text." in html
    assert "Data not available." not in html

    detail_requirement = next(
        req
        for req in derive_requirements(chart)
        if req.kind == "source" and req.binding == str(detail)
    )
    assert detail_requirement.check(None).message == "Detail text."


def test_an_element_key_an_html_id_cannot_carry_is_rejected(sample_run, tmp_path):
    """Such an id is escaped on the way into the page while plotly emits the
    escaped string inside its own script, so `getElementById` misses and the
    chart silently does not render."""
    from fabricgym._reporting.generate import UnsafeElementKeyError, generate
    from fabricgym._reporting.report import Report, Section
    from tests.unit.reporting.fixtures_reports import bandwidth_chart

    report = Report(
        id="test.unsafe",
        title="T",
        sections=[
            Section(
                key="perf",
                title="S",
                per_fabric=False,
                charts=[bandwidth_chart(id='eff"bw')],
            )
        ],
    )
    with pytest.raises(UnsafeElementKeyError) as exc:
        generate(report, [sample_run], output_dir=tmp_path)
    assert 'eff"bw' in str(exc.value)


def test_a_digest_separator_in_an_element_key_is_rejected(sample_run, tmp_path):
    """`#` and `@` separate a digest key's element, row and run parts, so an
    id containing one could file two different figures under one key."""
    from fabricgym._reporting.generate import UnsafeElementKeyError, generate
    from fabricgym._reporting.report import Report, Section
    from tests.unit.reporting.fixtures_reports import bandwidth_chart

    for bad in ("eff#bw", "eff@bw"):
        report = Report(
            id="test.unsafe",
            title="T",
            sections=[
                Section(key="perf", title="S", per_fabric=False, charts=[bandwidth_chart(id=bad)])
            ],
        )
        with pytest.raises(UnsafeElementKeyError):
            generate(report, [sample_run], output_dir=tmp_path)


def test_a_plugin_figure_id_colliding_with_a_chart_id_is_refused(sample_run, tmp_path, monkeypatch):
    """A workload slot's figure ids are resolved from the installed plugin at
    generate time, so they cannot be checked against the report's own keys
    up front. A collision would file two figures under one digest key and
    leave a parity comparison silently blind to one of them."""
    import plotly.graph_objects as go

    from fabricgym._reporting import generate as generate_mod
    from fabricgym._reporting.generate import DuplicateElementKeyError, generate
    from fabricgym._reporting.report import Report, Section, WorkloadSlot
    from tests.unit.reporting.fixtures_reports import bandwidth_chart

    monkeypatch.setattr(
        generate_mod,
        "build_plugin_diagnostic_figs",
        lambda _manifests, _loaders: [
            ("clos-8h", [("eff-bw", "Collides", "cdf", go.Figure(go.Scatter(x=[1], y=[1])))])
        ],
    )
    report = Report(
        id="test.slot-collision",
        title="T",
        sections=[
            Section(key="perf", title="S", per_fabric=False, charts=[bandwidth_chart()]),
            WorkloadSlot(key="workload", title="Workload Diagnostics"),
        ],
    )
    with pytest.raises(DuplicateElementKeyError) as exc:
        generate(report, [sample_run], output_dir=tmp_path)
    assert "eff-bw" in str(exc.value)


def test_a_report_whose_every_element_degrades_still_renders(sample_run, tmp_path):
    """No figure is built at all: the six parts and every placeholder must
    still be there, and the verdict is unaffected by a data gap.

    `DEGRADED_REPORT` declares no criteria, so its verdict is the
    empty-criteria `"no_criteria"` -- what this pins is that a wholly
    unmet element does not *move* it: an unrendered chart is a coverage
    gap, listed as such, and never a criterion failure.
    """
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import DEGRADED_REPORT

    res = generate(DEGRADED_REPORT, [sample_run], output_dir=tmp_path)
    html = res.html_path.read_text()
    assert 'class="plotly-graph-div"' not in html
    assert "Ingress rate data not available." in html
    assert [e.key for e in res.unmet] == ["nowhere"]
    assert res.verdict == "no_criteria"
    assert res.figure_digest == {}


def test_an_unmet_element_renders_its_most_diagnostic_reason(sample_run, tmp_path):
    """`ElementStatus.message` is `unmet_messages[0]` -- the most diagnostic
    reason, not the bland placeholder -- and it is the one the slot shows."""
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import MISSING_COLUMN_REPORT

    res = generate(MISSING_COLUMN_REPORT, [sample_run], output_dir=tmp_path)
    html = res.html_path.read_text()
    assert len(res.unmet) == 1
    status = res.unmet[0]
    assert status.message == status.unmet_messages[0]
    assert "frames_retransmitted_total" in status.message
    assert status.message in html
    assert "Data not available." not in html


def test_a_figure_with_no_traces_falls_back_to_the_placeholder(sample_run, tmp_path):
    """The `where` filter can empty a frame that `check()` judged available,
    so a chart can render successfully and still have nothing to show."""
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import EMPTY_FILTER_REPORT

    res = generate(EMPTY_FILTER_REPORT, [sample_run], output_dir=tmp_path)
    html = res.html_path.read_text()
    assert 'class="plotly-graph-div"' not in html
    assert "Data not available." in html
    # A chart that showed the reader nothing is a gap, whatever `check()`
    # concluded from the frame's shape alone.
    assert [e.key for e in res.unmet] == ["eff-bw"]
    assert res.figure_digest == {}


def test_a_per_fabric_section_over_one_run_renders_one_item(paused_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from fabricgym._reporting.report import Report, Section
    from tests.unit.reporting.fixtures_reports import bandwidth_chart

    report = Report(
        id="test.per-fabric",
        title="T",
        sections=[
            Section(key="perf", title="Per Fabric", per_fabric=True, charts=[bandwidth_chart()])
        ],
    )
    res = generate(report, [paused_run], output_dir=tmp_path)
    html = res.html_path.read_text()
    assert html.count('class="plotly-graph-div"') == 1
    assert "clos-8h" in html
    assert list(res.figure_digest) == ["eff-bw@clos-8h"]


def test_a_combined_chart_degrades_when_one_run_of_several_is_unmet(
    single_tier_run, multi_tier_run, tmp_path
):
    """A chart rendered once over the whole run set can still have one
    status per run, when a requirement on it declares `per_run` scope. It
    has one slot, and a chart that rendered for one fabric and not the
    other has not rendered."""
    from fabricgym._reporting.generate import generate
    from fabricgym._reporting.report import Chart, Report, Section
    from fabricgym._reporting.requirements import topology_tiers
    from tests.unit.reporting.fixtures_reports import bandwidth_chart

    base = bandwidth_chart()
    report = Report(
        id="test.mixed-scope",
        title="T",
        sections=[
            Section(
                key="perf",
                title="Primary Performance Trends",
                per_fabric=False,
                charts=[
                    Chart(
                        id=base.id,
                        chart=base.chart,
                        requires=[
                            topology_tiers(2, scope="per_run", quantifier="all", unknown="unmet")
                        ],
                    )
                ],
            )
        ],
    )
    res = generate(report, [multi_tier_run, single_tier_run], output_dir=tmp_path)
    assert [(e.key, e.run) for e in res.unmet] == [("eff-bw", "flat-4h")]
    assert res.figure_digest == {}
    assert "single-tier" in res.html_path.read_text()


def _uplinks_report(*, per_fabric: bool):
    """A section-scoped, per-run requirement -- the single-tier uplinks case."""
    from fabricgym._reporting.report import Report, Section
    from fabricgym._reporting.requirements import topology_tiers
    from tests.unit.reporting.fixtures_reports import bandwidth_chart

    return Report(
        id="test.uplinks",
        title="T",
        sections=[
            Section(
                key="uplinks",
                title="Fabric Uplink Utilization",
                per_fabric=per_fabric,
                requires=[topology_tiers(2, scope="per_run", quantifier="all", unknown="unmet")],
                charts=[bandwidth_chart()],
            )
        ],
    )


def test_one_excluded_fabric_does_not_cost_its_neighbour_its_charts(
    multi_tier_run, single_tier_run, tmp_path
):
    """A section-scoped requirement evaluated per run degrades per fabric in
    a per-fabric section. Collapsing the section would delete the charts of
    the fabric the requirement held for."""
    from fabricgym._reporting.generate import generate

    res = generate(
        _uplinks_report(per_fabric=True), [multi_tier_run, single_tier_run], output_dir=tmp_path
    )
    html = res.html_path.read_text()
    assert list(res.figure_digest) == ["eff-bw@clos-8h"]
    assert html.count('class="plotly-graph-div"') == 1
    # Scoped to the section body: the gap list restates the same reason, so
    # searching the whole page would pass even if the note never reached the
    # fabric's own slot.
    body = html[html.index('id="section-uplinks"') : html.index('id="coverage"')]
    assert "fabric is single-tier" in body
    # The section still renders as a section, not as one collapsed note.
    assert '<div class="subsection">' in html


def test_a_section_excluded_for_every_fabric_collapses_to_one_note(single_tier_run, tmp_path):
    """The rule the ported report applies: a section that is N/A on every
    fabric is one note line, not a section of identical placeholders."""
    from fabricgym._reporting.generate import generate

    res = generate(_uplinks_report(per_fabric=True), [single_tier_run], output_dir=tmp_path)
    html = res.html_path.read_text()
    assert res.figure_digest == {}
    assert '<div class="subsection">' not in html
    # One note for the section, not one per chart. Counted within the
    # sections region: provenance names the run directory, which happens to
    # be called "single-tier" too, and the gap list restates the reason.
    sections = html[html.index('id="section-uplinks"') : html.index('id="coverage"')]
    assert sections.count("single-tier") == 1
    assert '<p class="placeholder">' in sections


def test_a_combined_section_collapses_when_any_run_is_excluded(
    multi_tier_run, single_tier_run, tmp_path
):
    """A section rendered once over the run set has no per-fabric slot to
    push a note into, and the claim it renders is about the whole set."""
    from fabricgym._reporting.generate import generate

    res = generate(
        _uplinks_report(per_fabric=False), [multi_tier_run, single_tier_run], output_dir=tmp_path
    )
    html = res.html_path.read_text()
    assert res.figure_digest == {}
    assert 'class="plotly-graph-div"' not in html
    assert "single-tier" in html


def test_a_collapsible_section_renders_as_a_details_drilldown(quiet_buffer_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import BUFFER_REPORT

    html = generate(BUFFER_REPORT, [quiet_buffer_run], output_dir=tmp_path).html_path.read_text()
    assert '<details class="diagnostic">' in html


def test_a_finding_is_absent_from_the_rendered_gap_list(quiet_buffer_run, tmp_path):
    """Findings are results. The coverage section's gap list is for unmet
    elements only, or the best possible outcome reads as missing data."""
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import BUFFER_REPORT

    html = generate(BUFFER_REPORT, [quiet_buffer_run], output_dir=tmp_path).html_path.read_text()
    coverage = html[html.index('id="coverage"') :]
    assert "full buffer headroom" not in coverage
    assert "No gaps" in coverage
    # It is stated under results instead, once in its chart's slot and once
    # in the acceptance summary's findings list.
    results = html[html.index('id="acceptance"') : html.index('id="coverage"')]
    assert "<h3>Findings</h3>" in results
    assert "full buffer headroom" in results


def test_show_findings_false_omits_findings_from_the_page_only(quiet_buffer_run, tmp_path):
    """The page drops the Findings list and each finding's chart-slot message;
    the result and sidecar still carry them, since they are data."""
    import json

    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import BUFFER_REPORT

    res = generate(BUFFER_REPORT, [quiet_buffer_run], output_dir=tmp_path, show_findings=False)
    html = res.html_path.read_text()
    assert "<h3>Findings</h3>" not in html
    assert "full buffer headroom" not in html.lower()
    assert [f.status for f in res.findings] == ["finding"]
    assert json.loads(res.sidecar_path.read_text())["findings"]


def test_the_coverage_section_lists_every_declared_requirement(sample_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    html = generate(MINIMAL_REPORT, [sample_run], output_dir=tmp_path).html_path.read_text()
    coverage = html[html.index('id="coverage"') :]
    for requirement in MINIMAL_REPORT.requirements():
        assert requirement.statement in coverage


def test_an_empty_criteria_list_has_no_verdict_and_no_banner(sample_run, tmp_path):
    """A report that judged nothing must not read as having cleared
    anything: no criteria is `"no_criteria"`, never a green ACCEPTED, and
    never the word "unevaluable" either, which means a criterion could not
    be judged.

    The banner is pinned as the rendered element rather than the bare
    word, because "ACCEPTED" is a substring of "NOT ACCEPTED" and every
    verdict word here is a substring of another.
    """
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    res = generate(MINIMAL_REPORT, [sample_run], output_dir=tmp_path)
    assert res.criteria == []
    assert res.verdict == "no_criteria"
    html = res.html_path.read_text()
    assert "No acceptance criteria" in html
    assert 'class="overall-status' not in html  # no banner at all
    assert "NOT EVALUABLE" not in html and "unevaluable" not in html.lower()
    assert '<div class="overall-status pass">ACCEPTED</div>' not in html


def test_a_failing_criterion_renders_its_bound_and_measured_value(paused_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import PAUSE_REPORT

    res = generate(PAUSE_REPORT, [paused_run], output_dir=tmp_path)
    html = res.html_path.read_text()
    assert "No PFC pause frames occurred" in html
    assert "&lt;= 0.0" in html
    assert [c.status for c in res.criteria] == ["fail"]
    # The verdict a reader sees, not just the one a caller reads.
    assert '<div class="overall-status fail">NOT ACCEPTED</div>' in html
    # The measured value in its own cell: 120 pause frames at the leaf tier
    # and 3 at the spine, summed. A bare "123" could also match plotly
    # payload digits elsewhere on the page.
    assert "<td>123</td>" in html


def test_a_passing_report_says_so_in_words(clean_run, tmp_path):
    """A pass has to be earned by a criterion that was measured and held --
    `clean_run` records zero pause frames, so `PAUSE_REPORT`'s one
    criterion is evaluated and satisfied. A report declaring no criteria
    would render NOT EVALUABLE instead, which is the point of using one
    that declares some."""
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import PAUSE_REPORT

    res = generate(PAUSE_REPORT, [clean_run], output_dir=tmp_path)
    assert [c.status for c in res.criteria] == ["pass"]
    assert res.verdict == "pass"
    assert '<div class="overall-status pass">ACCEPTED</div>' in res.html_path.read_text()


def test_an_unevaluable_report_says_so_in_words(no_pfc_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import PAUSE_REPORT

    html = generate(PAUSE_REPORT, [no_pfc_run], output_dir=tmp_path).html_path.read_text()
    assert '<div class="overall-status info">NOT EVALUABLE</div>' in html


def test_a_refusal_needing_a_built_frame_still_lists_every_reason(sample_run, tmp_path):
    """The late refusal shape: `check()` had already classified elements and
    evaluated criteria before the report-scoped requirement refused."""
    from fabricgym._reporting.generate import ReportRefused, generate
    from tests.unit.reporting.fixtures_reports import LATE_REFUSAL_REPORT

    out = tmp_path / "out"
    with pytest.raises(ReportRefused) as exc:
        generate(LATE_REFUSAL_REPORT, [sample_run], output_dir=out)
    assert "fabricgym.queue_watermarks" in str(exc.value)
    # Nothing partial is written, not even the output directory.
    assert not out.exists()


def test_generating_over_no_runs_refuses(tmp_path):
    from fabricgym._reporting.generate import ReportRefused, generate
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    with pytest.raises(ReportRefused) as exc:
        generate(MINIMAL_REPORT, [], output_dir=tmp_path)
    assert "no runs" in str(exc.value)


def test_same_fabric_runs_get_distinct_labels_without_double_suffixing(
    sample_manifest, write_run, tmp_path
):
    """`check()` disambiguates the loaders it is handed, in place. Generation
    must read those labels rather than running the pass a second time."""
    from fabricgym._reporting.generate import generate
    from fabricgym._reporting.report import Report, Section
    from fabricgym._reporting.resolve import StoredRun
    from tests.unit.reporting.fixtures_reports import bandwidth_chart

    first = StoredRun.from_dir(write_run(sample_manifest, name="run-a"))
    second = StoredRun.from_dir(write_run(sample_manifest, name="run-b"))
    report = Report(
        id="test.two",
        title="T",
        sections=[
            Section(key="perf", title="Per Fabric", per_fabric=True, charts=[bandwidth_chart()])
        ],
    )
    res = generate(report, [first, second], output_dir=tmp_path)
    assert sorted(res.figure_digest) == ["eff-bw@clos-8h (run-a)", "eff-bw@clos-8h (run-b)"]
    assert "(run-a) (run-a)" not in res.html_path.read_text()


def test_a_workload_slot_with_no_diagnostics_renders_its_placeholder(sample_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import WORKLOAD_SLOT_REPORT

    res = generate(WORKLOAD_SLOT_REPORT, [sample_run], output_dir=tmp_path)
    html = res.html_path.read_text()
    assert "Workload Diagnostics" in html
    assert "No workload diagnostics available." in html
    # A slot declares nothing to require, so it is not a gap either.
    assert res.unmet == []


def test_non_interactive_output_omits_the_plotly_bundle(sample_run, tmp_path):
    """Static rendering needs no CDN script and no legend behaviour script.

    Exercised over a fully degraded report so no figure has to be rasterized
    (that path needs kaleido, which is not a test dependency)."""
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import DEGRADED_REPORT

    res = generate(DEGRADED_REPORT, [sample_run], output_dir=tmp_path, interactive=False)
    html = res.html_path.read_text()
    assert "cdn.plot.ly" not in html
    assert "legendSingleSelect" not in html


def test_interactive_output_carries_the_legend_single_select_script(sample_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    html = generate(MINIMAL_REPORT, [sample_run], output_dir=tmp_path).html_path.read_text()
    assert "cdn.plot.ly" in html
    assert "legendSingleSelect" in html


def test_interactive_output_loads_the_plotlyjs_the_figures_were_built_for(sample_run, tmp_path):
    """plotly.py writes figure JSON for the plotly.js it bundles; an older CDN
    copy draws that JSON with a library that predates it."""
    from plotly.offline import get_plotlyjs_version

    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    html = generate(MINIMAL_REPORT, [sample_run], output_dir=tmp_path).html_path.read_text()
    assert f'src="https://cdn.plot.ly/plotly-{get_plotlyjs_version()}.min.js"' in html


def test_a_topology_name_is_escaped_in_the_rendered_html(sample_manifest, write_run, tmp_path):
    """Topology names reach the page from a manifest, so they are escaped."""
    from fabricgym._reporting.generate import generate
    from fabricgym._reporting.resolve import StoredRun
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    sample_manifest["topology"]["name"] = "<script>alert(1)</script>"
    run = StoredRun.from_dir(write_run(sample_manifest, name="xss"))
    html = generate(MINIMAL_REPORT, [run], output_dir=tmp_path).html_path.read_text()
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_an_expandable_table_renders_a_row_per_key_with_its_detail_figure(paused_run, tmp_path):
    """An expandable table is not one figure: it is a summary table plus one
    detail figure per expandable row, which is why `render_chart` refuses
    the kind and this layer renders it."""
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import expandable_report

    res = generate(expandable_report(), [paused_run], output_dir=tmp_path)
    html = res.html_path.read_text()
    # Two switch tiers paused, so two disclosure rows each with its own figure.
    assert html.count('<details class="expandable-row">') == 2
    assert html.count('class="plotly-graph-div"') == 2
    # Header row, its labels, and cells formatted by each column's format spec.
    assert '<div class="er-row er-header">' in html
    for label in ("Tier", "Priority", "Pause Frames"):
        assert f'<span class="er-cell er-head">{label}</span>' in html
    assert '<span class="er-cell">120</span>' in html  # the leaf tier's pauses, at .0f
    assert res.unmet == []


def _pfc_run(sample_manifest, write_run, *, name: str, fabric: str, pause_frames: dict):
    """A stored run under ``fabric`` whose PFC counters recorded ``pause_frames``."""
    import copy

    from fabricgym._reporting.resolve import StoredRun
    from tests.unit.reporting.conftest import interface_telemetry

    manifest = copy.deepcopy(sample_manifest)
    manifest["topology"]["name"] = fabric
    return StoredRun.from_dir(
        write_run(manifest, name=name, timeseries=interface_telemetry(pause_frames))
    )


def test_an_expandable_table_concatenates_every_runs_rows(sample_manifest, write_run, tmp_path):
    """A combined expandable table spans the run set, both in the rows it
    lists and in what each row's detail figure plots. Reading only the first
    run still renders a plausible table, so this asserts the row set and the
    per-row point counts rather than that a table appeared."""
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import expandable_report

    first = _pfc_run(
        sample_manifest, write_run, name="run-a", fabric="clos-8h", pause_frames={"leaf1": 5.0}
    )
    # A tier the first run never paused, so a row can only come from here.
    second = _pfc_run(
        sample_manifest, write_run, name="run-b", fabric="flat-4h", pause_frames={"spine1": 9.0}
    )

    res = generate(expandable_report(), [first, second], output_dir=tmp_path)
    assert sorted(res.figure_digest) == ["pause_table#Leaf", "pause_table#Spine"]
    assert res.figure_digest["pause_table#Spine"]["points"] == [1]
    assert res.html_path.read_text().count('<details class="expandable-row">') == 2


def test_an_expandable_rows_detail_spans_every_run_that_has_that_key(
    sample_manifest, write_run, tmp_path
):
    """Both fabrics paused at the leaf tier, so that row's distribution is
    both fabrics' values -- two, not one fabric's one."""
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import expandable_report

    first = _pfc_run(
        sample_manifest, write_run, name="run-a", fabric="clos-8h", pause_frames={"leaf1": 5.0}
    )
    second = _pfc_run(
        sample_manifest, write_run, name="run-b", fabric="flat-4h", pause_frames={"leaf1": 9.0}
    )

    res = generate(expandable_report(), [first, second], output_dir=tmp_path)
    assert res.figure_digest["pause_table#Leaf"]["points"] == [2]


def test_each_expandable_detail_figure_is_keyed_by_its_row_in_the_digest(paused_run, tmp_path):
    """One digest entry per rendered detail figure, keyed by the row's own
    key value -- not its position, which reorders when a row is added."""
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import expandable_report

    res = generate(expandable_report(), [paused_run], output_dir=tmp_path)
    assert sorted(res.figure_digest) == ["pause_table#Leaf", "pause_table#Spine"]
    # Each detail figure is that tier's pauses, not the whole table.
    assert res.figure_digest["pause_table#Leaf"]["points"] == [1]


def test_a_per_fabric_expandable_table_keys_its_rows_by_fabric_too(paused_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import expandable_report

    res = generate(expandable_report(per_fabric=True), [paused_run], output_dir=tmp_path)
    assert sorted(res.figure_digest) == ["pause_table#Leaf@clos-8h", "pause_table#Spine@clos-8h"]


def _keyed_table_report(*, row_key_column: str = "key", columns=None):
    """An expandable table over the stand-in ``t.summary`` / ``t.detail`` pair."""
    from fabricgym._domain.visualization import ExpandableTableSpec, TableColumnSpec
    from fabricgym._reporting.report import Chart, Report, Section

    if columns is None:
        columns = [TableColumnSpec(col="label", label="Label")]

    return Report(
        id="test.keyed-table",
        title="T",
        sections=[
            Section(
                key="s",
                title="S",
                per_fabric=False,
                charts=[
                    Chart(
                        id="tbl",
                        placeholder="No detail samples available.",
                        chart=ExpandableTableSpec(
                            title="Table",
                            source="t.summary",
                            row_key_column=row_key_column,
                            detail_filter_column="key",
                            columns=columns,
                            detail=CdfSpec(
                                title="Detail", source="t.detail", columns=["v"], x_axis="v"
                            ),
                        ),
                    )
                ],
            )
        ],
    )


def _keyed_sources(summary_keys: list, detail_keys: list):
    import pandas as pd

    from fabricgym._reporting.sources import SourceSpec

    return [
        SourceSpec(
            name="t.summary",
            builder=lambda _loader: pd.DataFrame(
                {
                    "key": summary_keys,
                    "label": [f"row {i}" for i in range(len(summary_keys))],
                    "empty": [None] * len(summary_keys),
                }
            ),
        ),
        SourceSpec(
            name="t.detail",
            builder=lambda _loader: pd.DataFrame(
                {"key": detail_keys, "v": [float(i) for i in range(len(detail_keys))]}
            ),
        ),
    ]


def test_a_row_whose_detail_has_no_data_keeps_the_row_and_shows_a_placeholder(sample_run, tmp_path):
    """A summary row with no detail rows behind it stays in the table, and
    its disclosure shows the chart's placeholder rather than dropping the
    row."""
    from fabricgym._reporting.generate import generate

    res = generate(
        _keyed_table_report(),
        [sample_run],
        output_dir=tmp_path,
        extra_sources=_keyed_sources([1.0, 2.0], [1.0, 1.0]),
    )
    html = res.html_path.read_text()
    assert html.count('<details class="expandable-row">') == 2
    assert html.count('class="plotly-graph-div"') == 1
    assert "No detail samples available." in html
    assert "tbl#2" not in res.figure_digest


def test_an_expandable_table_with_no_rows_renders_its_placeholder_and_is_a_gap(
    sample_run, tmp_path
):
    """The summary source is available and carries the row key column, but
    that column holds no values, so there is no row to expand."""
    from fabricgym._reporting.generate import generate

    res = generate(
        _keyed_table_report(row_key_column="empty"),
        [sample_run],
        output_dir=tmp_path,
        extra_sources=_keyed_sources([1.0, 2.0], [1.0]),
    )
    html = res.html_path.read_text()
    assert '<details class="expandable-row">' not in html
    # The header row still renders, with the placeholder beneath it. Scoped
    # to the table's own markup: the gap list restates the same sentence, so
    # searching the whole page would pass even with an empty table body.
    table = html[html.index('class="expandable-table"') : html.index('id="coverage"')]
    assert '<span class="er-cell er-head">Label</span>' in table
    assert "No detail samples available." in table
    assert [e.key for e in res.unmet] == ["tbl"]


def test_the_detail_filter_names_a_column_of_the_detail_table(sample_run, tmp_path):
    """`detail_filter_column` is a column of the *detail* table, not of the
    summary -- the reading `derive` encodes by attributing it to the detail
    binding. The flagship table happens to use one name for both, so this
    uses two distinct names, where applying the filter to the wrong table's
    column name cannot go unnoticed.
    """
    import pandas as pd

    from fabricgym._domain.visualization import ExpandableTableSpec, TableColumnSpec
    from fabricgym._reporting.generate import generate
    from fabricgym._reporting.report import Chart, Report, Section
    from fabricgym._reporting.sources import SourceSpec

    summary = SourceSpec(
        name="t.summary",
        builder=lambda _loader: pd.DataFrame({"key": [1.0, 2.0], "label": ["a", "b"]}),
    )
    detail = SourceSpec(
        name="t.detail",
        builder=lambda _loader: pd.DataFrame({"filter": [1.0, 1.0, 2.0], "v": [10.0, 11.0, 12.0]}),
    )
    report = Report(
        id="test.distinct-filter",
        title="T",
        sections=[
            Section(
                key="s",
                title="S",
                per_fabric=False,
                charts=[
                    Chart(
                        id="tbl",
                        chart=ExpandableTableSpec(
                            title="Table",
                            source="t.summary",
                            row_key_column="key",
                            detail_filter_column="filter",
                            columns=[TableColumnSpec(col="label", label="Label")],
                            detail=CdfSpec(
                                title="Detail", source="t.detail", columns=["v"], x_axis="v"
                            ),
                        ),
                    )
                ],
            )
        ],
    )
    res = generate(report, [sample_run], output_dir=tmp_path, extra_sources=[summary, detail])
    assert sorted(res.figure_digest) == ["tbl#1", "tbl#2"]
    # Each row's detail is filtered to that row's key: two samples, then one.
    assert res.figure_digest["tbl#1"]["points"] == [2]
    assert res.figure_digest["tbl#2"]["points"] == [1]


def test_the_generic_renderer_still_refuses_the_kind_without_naming_a_doomed_module(
    sample_run,
):
    """`render_chart`'s contract is one spec to one Figure, which an
    expandable table cannot satisfy. Its refusal must not name the module
    the port deletes."""
    import pandas as pd
    import pytest as _pytest

    from fabricgym._reporting.render.chart_renderer import ChartRenderError, render_chart
    from tests.unit.reporting.fixtures_reports import pause_table

    spec = pause_table().chart
    with _pytest.raises(ChartRenderError) as exc:
        render_chart(spec, pd.DataFrame({"tier": ["Leaf"]}))
    assert "exp1" not in str(exc.value)
    assert "report layer" in str(exc.value)


def test_filename_stem_overrides_the_id_derived_stem(sample_run, tmp_path):
    """Both output files follow ``filename_stem`` when it is given.

    The parameter has had no caller since the CLI started deriving the stem
    from the report id, and an unexercised parameter is the kind that breaks
    the next time someone changes how filenames are built. It stays because
    it is the escape hatch for putting two renderings of one report in one
    directory -- which the id-derived stem cannot express.

    Asserted against the id-derived name too, so this fails if the override
    were quietly ignored: ``MINIMAL_REPORT`` would otherwise land on its own
    stem and the first two assertions alone could not tell the difference.
    """
    from fabricgym._reporting.generate import _stem, generate
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    res = generate(MINIMAL_REPORT, [sample_run], output_dir=tmp_path, filename_stem="custom")

    assert res.html_path.name == "custom.html"
    assert res.sidecar_path.name == "custom.sidecar.json"
    assert not (tmp_path / f"{_stem(MINIMAL_REPORT.id)}.html").exists()


def test_default_report_renders_traffic_run(sample_manifest, write_run, tmp_path):
    """A stored ``traffic`` run renders: provenance names the workload, and the core
    diagnostics report declines it (no chart specs) instead of raising."""
    import copy

    from fabricgym._reporting.generate import generate
    from fabricgym._reporting.reports.workload_diagnostics import WORKLOAD_DIAGNOSTICS
    from fabricgym._reporting.resolve import StoredRun, check
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    manifest = copy.deepcopy(sample_manifest)
    manifest.setdefault("tags", {}).update(workload="traffic", traffic_pattern="bisection")
    run = StoredRun.from_dir(write_run(manifest, name="traffic-run"))

    html = generate(MINIMAL_REPORT, [run], output_dir=tmp_path).html_path.read_text()

    assert "<td>Workload</td><td>traffic</td>" in html
    assert check(WORKLOAD_DIAGNOSTICS, [run]).refusals
