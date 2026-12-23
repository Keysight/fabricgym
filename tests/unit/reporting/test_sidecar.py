"""The sidecar is versioned and carries the four result families."""

import json

import pytest

pytestmark = pytest.mark.unit


def test_sidecar_is_versioned_and_complete(sample_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from fabricgym._reporting.sidecar import SIDECAR_SCHEMA_VERSION
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    res = generate(MINIMAL_REPORT, [sample_run], output_dir=tmp_path)
    doc = json.loads(res.sidecar_path.read_text())
    assert doc["schema_version"] == SIDECAR_SCHEMA_VERSION
    assert set(doc) >= {
        "schema_version",
        "report_id",
        "verdict",
        "criteria",
        "provenance",
        "findings",
        "unmet",
    }


def test_sidecar_is_json_serializable_with_numpy_scalars(numpy_scalar_run, tmp_path):
    """numpy scalars from analysis reach the result objects; json.dump must not choke."""
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import PAUSE_REPORT

    res = generate(PAUSE_REPORT, [numpy_scalar_run], output_dir=tmp_path)
    json.loads(res.sidecar_path.read_text())  # must not raise


# ---------------------------------------------------------------------------
# The version is pinned, the coercion is exhaustive, and the digest is the
# shape the port's parity gate compares figure *data* with.
# ---------------------------------------------------------------------------


def test_the_schema_version_is_two_since_no_criteria_has_its_own_verdict():
    from fabricgym._reporting.sidecar import SIDECAR_SCHEMA_VERSION

    assert SIDECAR_SCHEMA_VERSION == 2


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("np.int64", id="int64"),
        pytest.param("np.bool_", id="bool_"),
        pytest.param("np.float64", id="float64"),
        pytest.param("np.int32", id="int32"),
    ],
)
def test_every_numpy_scalar_kind_survives_serialization(value):
    """`np.float64` subclasses `float` and slips through; `np.int64` and
    `np.bool_` do not and crash `json.dump`. All of them must be coerced at
    this one boundary -- this has broken manifest saving in this repo."""
    import numpy as np

    from fabricgym._reporting.sidecar import jsonable

    scalar = {
        "np.int64": np.int64(7),
        "np.bool_": np.bool_(True),
        "np.float64": np.float64(1.5),
        "np.int32": np.int32(3),
    }[value]
    coerced = jsonable({"k": [scalar]})
    assert type(coerced["k"][0]) in (int, bool, float)
    assert json.loads(json.dumps(coerced)) == {"k": [scalar.item()]}


def test_non_finite_floats_become_null_rather_than_invalid_json():
    """`json.dump` writes bare `NaN`/`Infinity`, which no strict JSON parser
    accepts -- and an unpopulated congestion counter is NaN all the way
    through."""
    import numpy as np

    from fabricgym._reporting.sidecar import jsonable

    coerced = jsonable([float("nan"), float("inf"), np.float64("nan")])
    assert coerced == [None, None, None]
    assert json.loads(json.dumps(coerced, allow_nan=False)) == [None, None, None]


def test_a_path_and_an_unknown_object_serialize_as_text():
    from pathlib import Path

    from fabricgym._reporting.sidecar import jsonable

    assert jsonable(Path("/tmp/x")) == "/tmp/x"
    assert jsonable({1: object()})["1"].startswith("<object")


def test_the_figure_digest_fingerprints_each_traces_data(numpy_scalar_run, tmp_path):
    """A comparison of two reports reads this, not section titles: trace
    count, per-trace point count, and each trace's first and last x/y."""
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import PAUSE_REPORT

    res = generate(PAUSE_REPORT, [numpy_scalar_run], output_dir=tmp_path)
    doc = json.loads(res.sidecar_path.read_text())
    digest = doc["figure_digest"]["eff-bw"]
    assert digest["traces"] == 1
    assert digest["points"] == [2]
    # Two ingress-rate samples, 10 Gb/s each, at 2 s and 3 s into the epoch;
    # plotly hands the timestamps back as integer nanoseconds.
    assert digest["first"] == [[2_000_000_000, 10.0]]
    assert digest["last"] == [[3_000_000_000, 10.0]]
    assert res.figure_digest["eff-bw"] == digest


def test_the_digest_of_a_figure_with_no_traces_is_empty():
    import plotly.graph_objects as go

    from fabricgym._reporting.sidecar import figure_digest

    assert figure_digest(go.Figure()) == {
        "traces": 0,
        "points": [],
        "first": [],
        "last": [],
        "kinds": [],
        "checksums": [],
    }


def _heatmap(z):
    import plotly.graph_objects as go

    return go.Figure(go.Heatmap(z=z, x=["r0", "r1", "r2"], y=["q0", "q1"]))


def test_two_heatmaps_differing_in_one_z_cell_have_different_digests():
    """A heatmap's `x` and `y` are axis labels; `z` holds every value a
    reader looks at. A digest blind to `z` reports confidence it does not
    have -- the flagship report has three latency heatmaps, and all three
    could render wrong numbers behind an identical digest."""
    from fabricgym._reporting.sidecar import figure_digest

    baseline = figure_digest(_heatmap([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]]))
    changed = figure_digest(_heatmap([[1.0, 2.0, 3.0], [4.0, 5.5, 6.0]]))
    assert baseline != changed
    # Everything the digest used to record is identical between the two.
    for key in ("traces", "points", "first", "last", "kinds"):
        assert baseline[key] == changed[key]


def test_two_heatmaps_with_identical_z_have_identical_digests():
    """The other half of the contract: the fingerprint must be a function of
    the data, not noise -- otherwise every comparison fails."""
    from fabricgym._reporting.sidecar import figure_digest

    z = [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]]
    assert figure_digest(_heatmap(z)) == figure_digest(_heatmap([row[:] for row in z]))


def test_a_reshaped_z_of_the_same_values_is_detected():
    """Same numbers, different grid: a transposed pivot is a different chart."""
    from fabricgym._reporting.sidecar import figure_digest

    tall = figure_digest(_heatmap([[1.0, 2.0], [3.0, 4.0], [5.0, 6.0]]))
    wide = figure_digest(_heatmap([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]]))
    assert tall["checksums"] != wide["checksums"]


def test_an_int_and_float_spelling_of_one_value_digest_alike():
    """Two runs whose frames store one size as int64 and float64 must not
    read as a regression -- the same discipline `:g` applies to row keys."""
    from fabricgym._reporting.sidecar import figure_digest

    assert (
        figure_digest(_heatmap([[1, 2, 3], [4, 5, 6]]))["checksums"]
        == (figure_digest(_heatmap([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]]))["checksums"])
    )


def test_a_large_int_and_its_float_spelling_digest_alike():
    """Asserted at the magnitude where it can actually break. Small integers
    format identically whether or not they go through the canonical number
    format (`str(5)` and `f"{5:.12g}"` are both "5"), so they cannot tell a
    working equivalence from an accidental one. At 1e13 they diverge --
    "10000000000000" against "1e+13" -- and an int64 column meeting its
    float64 spelling would then false-fail a comparison.
    """
    from fabricgym._reporting.sidecar import _checksum

    assert _checksum([[10**13]]) == _checksum([[1e13]])


def test_a_missing_cell_and_a_not_a_number_cell_are_told_apart():
    """`None` and NaN both render as an em dash, so this is a deliberate
    choice rather than an obvious one: they keep distinct labels.

    A gate's two error directions are not symmetric. Collapsing them would
    make a column that changed from absent to NaN (or the reverse) compare
    equal, which certifies a report nobody checked; keeping them apart can
    at worst raise a comparison on a column whose dtype flipped while its
    content did not, which costs a human one look. The conservative
    direction is the one that cannot certify a wrong report.
    """
    from fabricgym._reporting.sidecar import _canonical, _checksum

    assert _canonical(None) == "null"
    assert _checksum([[None]]) != _checksum([[float("nan")]])


@pytest.mark.parametrize(("value", "label"), [(True, "true"), (False, "false")])
def test_a_boolean_keeps_a_label_no_number_can_collide_with(value, label):
    """`is_warmup` is a real boolean column in this repo's tables. Rendering
    a boolean as its integer value would let a column that flipped from
    `True` to `1` -- a genuine dtype regression -- hash identically.
    """
    from fabricgym._reporting.sidecar import _canonical, _checksum

    assert _canonical(value) == label
    assert _checksum([[value]]) != _checksum([[int(value)]])


@pytest.mark.parametrize("kind", ["scatter", "bar", "table", "heatmap", "text"])
def test_a_change_no_endpoint_would_reveal_is_detected_for_every_trace_type(kind):
    """`first`/`last` see only the endpoints, so an interior value -- or a
    middle table column -- moved silently. Every trace type this renderer
    emits is fingerprinted over its whole data now."""
    import plotly.graph_objects as go

    from fabricgym._reporting.sidecar import figure_digest

    def build(middle):
        if kind == "scatter":
            return go.Figure(go.Scatter(x=[1, 2, 3], y=[1.0, middle, 3.0]))
        if kind == "bar":
            return go.Figure(go.Bar(x=["a", "b", "c"], y=[1.0, middle, 3.0]))
        if kind == "text":
            return go.Figure(
                go.Scatter(x=[1, 2, 3], y=[1.0, 2.0, 3.0], text=["a", str(middle), "c"])
            )
        if kind == "heatmap":
            return go.Figure(go.Heatmap(z=[[1.0, middle, 3.0]]))
        return go.Figure(
            go.Table(
                header={"values": ["a", "b", "c"]},
                cells={"values": [[1, 2], [middle, middle], [5, 6]]},
            )
        )

    baseline = figure_digest(build(2.0))
    changed = figure_digest(build(2.5))
    assert baseline != changed, f"{kind}: an interior change went unnoticed"
    assert figure_digest(build(2.0)) == baseline


@pytest.mark.parametrize(
    ("value", "spelling"),
    [
        (float("nan"), "nan"),
        (float("inf"), "inf"),
        (float("-inf"), "-inf"),
    ],
)
def test_the_number_format_spells_non_finites_the_way_the_labels_assume(value, spelling):
    """A canary on an assumption, not on our own code.

    `_canonical` states the three non-finite labels explicitly, and that
    branch is byte-for-byte what `f"{value:.12g}"` already produces -- so no
    test can distinguish the branch's presence from its absence. The real
    future risk is not that the branch is removed; it is that a Python
    point release changes how `%g` spells these three values, which would
    silently invalidate every committed baseline while every other test
    stayed green. This turns that untestable dependency into a testable
    assumption: if the spelling ever moves, this fails and says so.
    """
    assert f"{value:.12g}" == spelling


@pytest.mark.parametrize(
    ("value", "label"),
    [
        (float("nan"), "nan"),
        (float("inf"), "inf"),
        (float("-inf"), "-inf"),
    ],
)
def test_each_non_finite_value_canonicalizes_to_its_own_label(value, label):
    """Asserted as a mapping, not as a count.

    Three distinct labels attached to the wrong three values still gives
    three distinct hashes, so counting them cannot tell a correct mapping
    from a permuted one -- and a permuted one silently relabels every
    stored baseline.
    """
    from fabricgym._reporting.sidecar import _canonical

    assert _canonical(value) == label


def test_the_three_non_finite_values_are_told_apart():
    """A ratio column whose divisor hits zero goes from NaN to infinity.
    Both are "not a number", and hashing them alike would hide that flip."""
    import plotly.graph_objects as go

    from fabricgym._reporting.sidecar import figure_digest

    def checksum(value):
        return figure_digest(go.Figure(go.Scatter(x=[1, 2], y=[1.0, value])))["checksums"]

    assert len({tuple(checksum(v)) for v in (float("nan"), float("inf"), float("-inf"), 1.0)}) == 4


@pytest.mark.parametrize("column", [0, 1, 2])
def test_a_change_in_any_table_column_is_detected(column):
    """Every column, not only an interior one: a `[:-1]` slice over the cell
    columns would go unnoticed by a middle-column perturbation, and the
    flagship's summary table is the widest thing in the report.

    Asserted on `checksums` alone, deliberately. A `go.Table`'s `first` and
    `last` are computed from the first and last cell columns independently
    of the checksum, so comparing whole digests would let the first- and
    last-column cases pass on those fields whether or not the checksum
    reads the column at all -- leaving this test unable to own the gap it
    exists for. Only the middle column is checksum-only by construction.
    """
    import plotly.graph_objects as go

    from fabricgym._reporting.sidecar import figure_digest

    def checksums(values):
        return figure_digest(
            go.Figure(
                go.Table(
                    header={"values": ["a", "b", "c"]},
                    cells={"values": values},
                )
            )
        )["checksums"]

    baseline = [[1, 2], [3, 4], [5, 6]]
    changed = [list(col) for col in baseline]
    changed[column] = [value + 0.5 for value in changed[column]]
    assert checksums(baseline) != checksums(changed), (
        f"column {column} is absent from the checksum inputs"
    )


def test_values_differing_at_the_seventh_significant_digit_are_distinguished():
    """The canonical number format's precision is a deliberate choice, and
    this is the side of it that says the format may not be coarsened: six
    significant digits would collapse these two into one."""
    from fabricgym._reporting.sidecar import _checksum

    assert _checksum([[1.0000001]]) != _checksum([[1.0000002]])


def test_values_differing_beyond_the_twelfth_significant_digit_hash_alike():
    """And the side that says it may not be tightened. The tolerance exists
    so a baseline does not false-fail on float noise in the last bits; two
    values this close are the same measurement."""
    from fabricgym._reporting.sidecar import _checksum

    assert _checksum([[1.0000000000001]]) == _checksum([[1.0000000000002]])


def test_two_series_swapping_their_legend_labels_is_detected():
    """One fabric's data rendered under another's name is a wrong chart, and
    every other field in the digest is identical when it happens."""
    import plotly.graph_objects as go

    from fabricgym._reporting.sidecar import figure_digest

    def build(first, second):
        return go.Figure(
            [
                go.Scatter(x=[1, 2], y=[1.0, 2.0], name=first),
                go.Scatter(x=[1, 2], y=[3.0, 4.0], name=second),
            ]
        )

    baseline = figure_digest(build("clos-8h", "flat-4h"))
    swapped = figure_digest(build("flat-4h", "clos-8h"))
    for key in ("traces", "points", "first", "last", "kinds"):
        assert baseline[key] == swapped[key]
    assert baseline["checksums"] != swapped["checksums"]


def test_the_digest_names_each_traces_type():
    import plotly.graph_objects as go

    from fabricgym._reporting.sidecar import figure_digest

    fig = go.Figure([go.Scatter(x=[1], y=[1]), go.Bar(x=[1], y=[1])])
    assert figure_digest(fig)["kinds"] == ["scatter", "bar"]


def _golden_figure():
    """One figure exercising every part of the canonical form at once.

    A heatmap pins `z`'s row grouping and order; a scatter pins the series
    name, the point labels, all three non-finite values in known positions,
    and a value that needs more than six significant digits to tell from
    its neighbour; a three-column table pins every cell column including
    the last. Any change to precision, to a non-finite label, to which
    fields are read, or to ordering moves one of the pinned constants.
    """
    import plotly.graph_objects as go

    return go.Figure(
        [
            go.Heatmap(z=[[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]], x=["r0", "r1", "r2"], y=["q0", "q1"]),
            go.Scatter(
                name="clos-8h",
                x=[1, 2, 3, 4],
                y=[float("nan"), float("inf"), float("-inf"), 1.000000123456],
                text=["p", "q", "r", "s"],
            ),
            go.Table(
                header={"values": ["first", "middle", "last"]},
                cells={"values": [[1, 2], [3.5, 4.5], [5, 6]]},
            ),
        ]
    )


def test_the_checksum_is_pinned_to_an_exact_value():
    """A committed baseline is compared against a digest computed later, so
    the bytes are pinned here: a change to the canonical form is a change to
    every stored baseline, and must be a deliberate, visible edit.

    This is the one assertion that makes the whole canonicalization layer
    tamper-evident rather than each of its properties separately guarded --
    precision, non-finite labels, which fields are read, column coverage
    and ordering all land on these three constants.
    """
    from fabricgym._reporting.sidecar import figure_digest

    digest = figure_digest(_golden_figure())
    assert digest["kinds"] == ["heatmap", "scatter", "table"]
    assert digest["points"] == [3, 4, 2]
    assert digest["checksums"] == [
        "b3ce9ddfcb062754",
        "3ce98999df8738c0",
        "ac31254a7bfa6327",
    ]


def test_the_checksum_does_not_depend_on_the_interpreters_hash_seed():
    """Cross-process stability, asserted rather than assumed: the built-in
    `hash()` is randomized per process by default, and a digest built on it
    would compare unequal against its own committed baseline."""
    import subprocess
    import sys

    script = (
        "import plotly.graph_objects as go;"
        "from fabricgym._reporting.sidecar import figure_digest;"
        "print(figure_digest(go.Figure(go.Heatmap(z=[[1.0,2.0],[3.0,4.0]],"
        "x=['a','b'],y=['c','d'])))['checksums'][0])"
    )
    outs = []
    for seed in ("1", "12345"):
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            env={"PYTHONHASHSEED": seed, "PATH": "/usr/bin:/bin"},
            check=True,
        )
        outs.append(proc.stdout.strip())
    assert outs[0] == outs[1]
    assert len(outs[0]) == 16


def test_a_pointless_trace_keeps_its_place_in_the_endpoint_arrays():
    """`points`, `kinds`, `first`, `last` and `checksums` are read
    positionally against each other when a person hand-diffs two digests at
    the gate, so a trace with nothing to plot is padded, not skipped --
    skipping it would shift every trace after it by one."""
    import plotly.graph_objects as go

    from fabricgym._reporting.sidecar import figure_digest

    digest = figure_digest(go.Figure([go.Scatter(x=[], y=[]), go.Scatter(x=[1, 2], y=[3.0, 4.0])]))
    assert digest["points"] == [0, 2]
    assert digest["first"] == [None, [1, 3.0]]
    assert digest["last"] == [None, [2, 4.0]]
    assert len(digest["kinds"]) == len(digest["checksums"]) == 2


def test_a_table_figure_contributes_its_cell_counts_to_the_digest():
    """A `go.Table` trace has no x/y at all. Falling back to its cell
    columns keeps a table chart comparable rather than reducing it to a
    trace count the gate cannot regress on."""
    import plotly.graph_objects as go

    from fabricgym._reporting.sidecar import figure_digest

    fig = go.Figure(go.Table(header={"values": ["a", "b"]}, cells={"values": [[1, 2], [3, 4]]}))
    digest = figure_digest(fig)
    assert digest["traces"] == 1
    assert digest["points"] == [2]
    assert digest["first"] == [[1, 3]]
    assert digest["last"] == [[2, 4]]


def test_the_sidecar_records_every_result_family_and_its_provenance(paused_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import PAUSE_REPORT

    res = generate(PAUSE_REPORT, [paused_run], output_dir=tmp_path)
    doc = json.loads(res.sidecar_path.read_text())
    assert doc["report_id"] == "test.pause"
    assert doc["verdict"] == "fail"
    assert [c["status"] for c in doc["criteria"]] == ["fail"]
    assert doc["criteria"][0]["id"] == "no-pause"
    assert doc["criteria"][0]["run"] == "clos-8h"
    assert doc["findings"] == [] and doc["unmet"] == []
    assert [p["label"] for p in doc["provenance"]] == ["clos-8h"]
    assert doc["provenance"][0]["run_id"] == "2026-02-10T10-30-45"


def test_the_sidecar_carries_a_findings_and_gap_record(quiet_buffer_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import BUFFER_REPORT

    res = generate(BUFFER_REPORT, [quiet_buffer_run], output_dir=tmp_path)
    doc = json.loads(res.sidecar_path.read_text())
    assert [f["key"] for f in doc["findings"]] == ["watermark"]
    assert "full buffer headroom" in doc["findings"][0]["message"]
    # Every unmet reason travels, most diagnostic first, even for a finding.
    assert doc["findings"][0]["unmet_messages"]
    assert doc["unmet"] == []


def test_the_sidecar_is_written_atomically(tmp_path, monkeypatch):
    """A crash mid-write must not leave a truncated document a consumer
    would parse as valid output.

    Asserted on the write itself rather than on the absence of a leftover
    temp file, which a plain `write_text` would satisfy just as well.
    """
    from fabricgym._reporting import sidecar as sidecar_mod

    calls: list[tuple] = []
    monkeypatch.setattr(
        sidecar_mod, "atomic_write_text", lambda path, text: calls.append((path, text))
    )
    target = tmp_path / "s.json"
    sidecar_mod.write_sidecar(target, {"schema_version": 1})
    assert [path for path, _ in calls] == [target]
    assert calls[0][1].endswith("\n")
    assert json.loads(calls[0][1]) == {"schema_version": 1}


def test_the_sidecar_leaves_no_temp_file_behind(sample_run, tmp_path):
    from fabricgym._reporting.generate import generate
    from tests.unit.reporting.fixtures_reports import MINIMAL_REPORT

    res = generate(MINIMAL_REPORT, [sample_run], output_dir=tmp_path)
    assert not list(tmp_path.glob("*.tmp"))
    assert res.sidecar_path.read_text().endswith("\n")


def _time_figure(xs):
    import plotly.graph_objects as go

    return go.Figure(go.Scatter(x=xs, y=[1.0, 2.0]))


def test_datetime_axes_digest_equal_across_types():
    import datetime

    import numpy as np
    import pandas as pd

    from fabricgym._reporting.sidecar import figure_digest

    stamps = ["2026-01-02T03:04:05.123456789", "2026-01-02T03:04:06.000000001"]
    as_datetime = [
        datetime.datetime(2026, 1, 2, 3, 4, 5, 123456),
        datetime.datetime(2026, 1, 2, 3, 4, 6, 0),
    ]
    as_np = np.array(stamps, dtype="datetime64[ns]")
    as_pd = [pd.Timestamp(s) for s in stamps]
    # datetime has microsecond resolution, so compare it with ns-truncated twins.
    truncated = [pd.Timestamp(v) for v in as_datetime]
    assert figure_digest(_time_figure(as_datetime)) == figure_digest(_time_figure(truncated))
    assert figure_digest(_time_figure(as_np)) == figure_digest(_time_figure(as_pd))
    assert figure_digest(_time_figure(as_np))["first"][0][0] == pd.Timestamp(stamps[0]).value

    micro = np.array([np.datetime64(v, "ns") for v in as_datetime])
    assert figure_digest(_time_figure(micro)) == figure_digest(_time_figure(as_datetime))

    off = np.array([stamps[0], "2026-01-02T03:04:06.000000002"], dtype="datetime64[ns]")
    assert figure_digest(_time_figure(off)) != figure_digest(_time_figure(as_np))
