"""Presets: named starting points a methodology publishes for an experiment."""

from __future__ import annotations

import pytest
import yaml

from fabricgym import methodologies as ex
from fabricgym._methodologies import events, record
from fabricgym._methodologies.registry import MethodologyRegistry
from tests.unit.methodologies.conftest import make_methodology

pytestmark = pytest.mark.unit

CAP = {
    "name": "cap-l1-eth3",
    "kind": "clab-rate",
    "target": {"node": "l1", "interface": "eth3"},
    "params": {"rate": "1gbit"},
    "trigger": {"anchor": {"kind": "run_start"}, "tolerance": 1.0},
}
OTHER = {**CAP, "name": "cap-l2-eth3"}
DEMO = ex.Preset(
    "demo",
    "A demo",
    "What the demo does.",
    params={"values": [3, 4], "repeats": 2},
    impairments=(CAP,),
    fabric="examples/x.yaml",
)


@pytest.fixture
def registry():
    r = MethodologyRegistry()
    r.register(make_methodology(presets=(DEMO, ex.Preset("plain", "Plain", "No extras."))))
    return r


def _build(tmp_path, registry, **kw):
    return record.build_record(
        "test.sweep",
        name="c1",
        target="clos@lab",
        root=tmp_path / "results",
        cwd=tmp_path,
        registry=registry,
        **kw,
    )


def test_a_preset_defaults():
    p = ex.Preset("a", "A", "d")
    assert (p.params, p.impairments, p.fabric) == ({}, (), None)


@pytest.mark.parametrize("name", ["", "has space", "a.b", "a/b", "é"])
def test_a_bad_preset_name_raises(name):
    with pytest.raises(ex.MethodologyError, match="preset name"):
        ex.Preset(name, "T", "d")


def test_duplicate_preset_names_raise():
    with pytest.raises(
        ex.MethodologyError, match=r"methodology test\.sweep: preset a is defined twice"
    ):
        make_methodology(presets=(ex.Preset("a", "A", "d"), ex.Preset("a", "B", "e")))


def test_presets_default_to_none():
    assert make_methodology().presets == ()


def test_preset_params_apply_over_defaults_and_flags_win(tmp_path, registry):
    built = _build(tmp_path, registry, preset="demo", param_flags=("repeats=5",))
    assert built.record.params == {"values": [3, 4], "repeats": 5, "label": "x"}
    assert built.record.preset == "demo"


def test_a_params_file_beats_the_preset(tmp_path, registry):
    file = tmp_path / "p.yaml"
    file.write_text(yaml.safe_dump({"values": [9]}))
    built = _build(tmp_path, registry, preset="demo", params_file=file)
    assert built.record.params == {"values": [9], "repeats": 2, "label": "x"}


def test_preset_impairments_land_in_the_record(tmp_path, registry):
    built = _build(tmp_path, registry, preset="demo")
    assert built.record.impairments == [CAP]


def test_a_given_impairments_list_replaces_the_presets(tmp_path, registry):
    assert _build(tmp_path, registry, preset="demo", impairments=[OTHER]).record.impairments == [
        OTHER
    ]


def test_an_empty_impairments_list_still_replaces_the_presets(tmp_path, registry):
    assert _build(tmp_path, registry, preset="demo", impairments=[]).record.impairments == []


def test_preset_params_are_not_shared_between_records(tmp_path, registry):
    _build(tmp_path, registry, preset="demo", param_flags=("values=[7]",))
    assert DEMO.params["values"] == [3, 4]


def test_no_preset_leaves_the_record_as_before(tmp_path, registry):
    built = _build(tmp_path, registry, param_flags=("values=[1]",))
    assert built.record.preset is None and built.record.impairments == []


def test_an_unknown_preset_lists_the_names(tmp_path, registry):
    with pytest.raises(record.RecordError) as exc:
        _build(tmp_path, registry, preset="nope")
    assert str(exc.value) == (
        "--preset nope: methodology test.sweep has no such preset; it has: demo, plain"
    )


def test_an_unknown_preset_on_a_methodology_with_none(tmp_path):
    r = MethodologyRegistry()
    r.register(make_methodology())
    with pytest.raises(record.RecordError) as exc:
        _build(tmp_path, r, preset="nope")
    assert str(exc.value) == (
        "--preset nope: methodology test.sweep has no such preset; it has none"
    )


def test_a_preset_record_resumes_unedited(tmp_path, registry):
    built = _build(tmp_path, registry, preset="demo")
    loaded = record.write_record(built)
    frozen = events.freeze_on_first_run(loaded, loaded.methodology.params(**loaded.record.params))
    events.journal(frozen).append("start", sha256=frozen.sha256)
    again = record.load_record(tmp_path / "results", "c1", registry=registry)
    assert events.edited_after_first_run(again) is None
    assert again.record.preset == "demo" and again.record.impairments == [CAP]
