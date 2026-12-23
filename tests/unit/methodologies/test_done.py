import dataclasses

from fabricgym import methodologies as ex
from fabricgym._methodologies.done import finished_ids, match, read_back, scan_done
from fabricgym._methodologies.values import METHODOLOGY_TAG
from tests.unit.methodologies.conftest import add_run

KEY = "sweep|x"  # the test methodology's key for label x


def test_done_keeps_only_this_experiments_finished_comparable_runs(write_record, results):
    loaded = write_record()
    add_run(
        results, "2026-10-01T00-00-01", {"experiment": "c1", "sweep.value": 1, "sweep.label": "x"}
    )
    add_run(
        results, "2026-10-01T00-00-02", {"experiment": "c2", "sweep.value": 1, "sweep.label": "x"}
    )
    add_run(
        results, "2026-10-01T00-00-03", {"experiment": "c1", "sweep.value": 1, "sweep.label": "y"}
    )
    add_run(results, "2026-10-01T00-00-04", {"experiment": "c1", "other": 1})
    add_run(
        results,
        "2026-10-01T00-00-05",
        {"experiment": "c1", "sweep.value": 2, "sweep.label": "x"},
        manifest=False,
    )
    add_run(
        results, "2026-10-01T00-00-06", {"experiment": "c1", "sweep.value": 1.0, "sweep.label": "x"}
    )
    done = scan_done(loaded, results.parent, KEY)
    assert [r.run_id for r in done["v-1"]] == ["2026-10-01T00-00-01", "2026-10-01T00-00-06"]
    assert done["v-2"] == ()
    assert finished_ids(results.parent) == {f"2026-10-01T00-00-0{i}" for i in (1, 2, 3, 4, 6)}


def test_run_of_another_methodology_with_the_same_name_is_not_done(write_record, results):
    tags = {"experiment": "c1", "sweep.value": 1, "sweep.label": "x"}
    add_run(results, "2026-10-01T00-00-01", tags)
    add_run(results, "2026-10-01T00-00-02", {**tags, METHODOLOGY_TAG: "other.methodology"})
    done = scan_done(write_record(), results.parent, KEY)
    assert [r.run_id for r in done["v-1"]] == ["2026-10-01T00-00-01"]


def test_a_raising_reader_skips_that_run(write_record, registry, results):
    def boom(m):
        raise RuntimeError("bad")

    registry._methodologies["test.sweep"] = dataclasses.replace(
        registry.get("test.sweep"), slot=boom
    )
    add_run(
        results, "2026-10-01T00-00-01", {"experiment": "c1", "sweep.value": 1, "sweep.label": "x"}
    )
    assert len(scan_done(write_record(), results.parent, KEY)) == 0


def test_match_consumes_oldest_first_and_counts_repeats(write_record, results):
    loaded = write_record("values=[1, 2]", "repeats=2")
    for i in (1, 2, 3):
        add_run(
            results,
            f"2026-10-01T00-00-0{i}",
            {"experiment": "c1", "sweep.value": 1, "sweep.label": "x"},
        )
    nxt = loaded.methodology.plan(loaded.params, None, scan_done(loaded, results.parent, KEY))
    rows = match(nxt, scan_done(loaded, results.parent, KEY))
    assert [(s.name, r.run_id if r else None) for s, r in rows] == [
        ("v-1-1", "2026-10-01T00-00-01"),
        ("v-1-2", "2026-10-01T00-00-02"),
        ("v-2-1", None),
        ("v-2-2", None),
    ]


def test_read_back(write_record):
    loaded = write_record()
    step = loaded.methodology.plan(loaded.params, None, ex.Done({})).steps[0]
    ok = {
        "tags": {
            "experiment": "c1",
            METHODOLOGY_TAG: "test.sweep",
            "sweep.value": 1,
            "sweep.label": "x",
        }
    }
    assert read_back(loaded, ok, step, KEY) is None
    assert "experiment" in read_back(
        loaded, {"tags": {**ok["tags"], "experiment": "c2"}}, step, KEY
    )
    wrong = read_back(loaded, {"tags": {**ok["tags"], METHODOLOGY_TAG: "other"}}, step, KEY)
    assert "methodology tag is 'other'" in wrong
    assert "key" in read_back(loaded, {"tags": {**ok["tags"], "sweep.label": "y"}}, step, KEY)
    assert "slot" in read_back(loaded, {"tags": {**ok["tags"], "sweep.value": 2}}, step, KEY)
    # no sweep.value: the fixture's run_key is None, so the key check fires first
    assert "key" in read_back(
        loaded,
        {"tags": {"experiment": "c1", METHODOLOGY_TAG: "test.sweep", "sweep.label": "x"}},
        step,
        KEY,
    )


def test_read_back_names_a_missing_slot(write_record, registry):
    registry._methodologies["test.sweep"] = dataclasses.replace(
        registry.get("test.sweep"), run_key=lambda m: "sweep|x"
    )
    loaded = write_record()
    step = loaded.methodology.plan(loaded.params, None, ex.Done({})).steps[0]
    reason = read_back(
        loaded, {"tags": {"experiment": "c1", METHODOLOGY_TAG: "test.sweep"}}, step, KEY
    )
    assert "slot None" in reason


def test_results_root_follows_the_env(tmp_path, monkeypatch):
    from fabricgym._methodologies.done import results_root

    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path / "r"))
    assert results_root() == tmp_path / "r"
    assert not (tmp_path / "r").exists()


def test_results_root_defaults_to_the_workspace_results_dir(monkeypatch):
    from fabricgym._config.installation.api import current
    from fabricgym._methodologies.done import results_root

    monkeypatch.delenv("FABRICGYM_RESULTS_ROOT", raising=False)
    assert results_root() == current().workspace / "results"
