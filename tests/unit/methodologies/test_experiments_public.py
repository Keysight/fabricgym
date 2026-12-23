"""The public experiment grouping, records fingerprint and record test helper."""

from __future__ import annotations

from fabricgym._methodologies.events import JOURNAL, EventLog
from fabricgym.methodologies import (
    EXPERIMENT_TAG,
    Experiment,
    ExperimentRun,
    ExperimentSetup,
    FilledSlot,
    MethodologyRegistry,
    SelectionError,
    discover_methodologies,
    group_experiments,
    records_fingerprint,
)
from fabricgym.testing import write_experiment_record


def test_public_names_are_importable():
    assert EXPERIMENT_TAG == "experiment"
    assert issubclass(SelectionError, ValueError)
    assert Experiment.__name__ == "Experiment"


def test_fingerprint_is_stable_when_nothing_changes(tmp_path):
    assert records_fingerprint(tmp_path) == records_fingerprint(tmp_path)
    write_experiment_record(tmp_path, "a", "demo.sweep")
    assert records_fingerprint(tmp_path) == records_fingerprint(tmp_path)


def test_fingerprint_changes_when_a_record_with_no_runs_appears(tmp_path):
    before = records_fingerprint(tmp_path)
    write_experiment_record(tmp_path, "fresh", "demo.sweep")
    assert records_fingerprint(tmp_path) != before


def test_fingerprint_changes_when_a_plan_event_is_appended(tmp_path):
    directory = write_experiment_record(tmp_path, "fresh", "demo.sweep", plan=(["a"], False, "k"))
    before = records_fingerprint(tmp_path)
    EventLog(directory / JOURNAL).append("plan", slots=["a", "b"], complete=True, key="k")
    assert records_fingerprint(tmp_path) != before


def test_fingerprint_changes_when_a_plan_journal_first_appears(tmp_path):
    write_experiment_record(tmp_path, "fresh", "demo.sweep")
    before = records_fingerprint(tmp_path)
    write_experiment_record(tmp_path, "other", "demo.sweep", plan=(["a"], False, "k"))
    assert records_fingerprint(tmp_path) != before


def test_fingerprint_changes_when_a_record_is_removed(tmp_path):
    directory = write_experiment_record(tmp_path, "fresh", "demo.sweep")
    before = records_fingerprint(tmp_path)
    (directory / "experiment.yaml").unlink()
    assert records_fingerprint(tmp_path) != before


def test_written_record_is_grouped_as_created(tmp_path):
    write_experiment_record(tmp_path, "fresh", "demo.sweep", target="x")
    (e,) = group_experiments(MethodologyRegistry(), [], tmp_path)
    assert e.name == "fresh" and e.status == "created"
    assert e.methodology_id == "demo.sweep" and e.planned is None


def test_written_plan_attaches_to_the_experiment(tmp_path):
    write_experiment_record(tmp_path, "fresh", "demo.sweep", plan=(["s1", "s2"], True, "k"))
    (e,) = group_experiments(MethodologyRegistry(), [], tmp_path)
    assert e.planned == ("s1", "s2") and e.plan_complete


def test_discover_methodologies_returns_the_registry():
    reg = MethodologyRegistry()
    assert discover_methodologies(reg) is reg


def test_grouped_run_and_slot_fields_are_readable_publicly(tmp_path):
    from fabricgym.reporting import Slot

    run = ExperimentRun("r1", "finished", "2026-10-01T10:00:00+00:00")
    assert (run.run_id, run.state, run.started, run.finished) == (
        "r1",
        "finished",
        "2026-10-01T10:00:00+00:00",
        True,
    )
    filled = FilledSlot(Slot("s", "S", "pick"), (run,))
    assert filled.slot.id == "s" and filled.candidates == (run,) and filled.others == ()
    assert filled.default() == ["r1"]
    write_experiment_record(tmp_path, "fresh", "demo.sweep", plan=(["s"], False, "k"))
    (e,) = group_experiments(MethodologyRegistry(), [], tmp_path)
    assert e.members == () and e.unslotted == ()
    assert [f.slot.id for f in e.slots] == ["s"] and all(isinstance(f, FilledSlot) for f in e.slots)


def test_a_written_record_s_setup_reads_back_publicly(tmp_path):
    cap = {
        "name": "cap",
        "kind": "clab-rate",
        "target": {"node": "leaf1"},
        "params": {"rate": "1gbit"},
    }
    write_experiment_record(
        tmp_path,
        "e1",
        "demo.sweep",
        target="clos",
        params={"cycles": 5},
        preset="quick",
        impairments=[cap],
    )
    (e,) = group_experiments(MethodologyRegistry(), [], tmp_path)
    assert isinstance(e.setup, ExperimentSetup)
    assert (e.setup.target, e.setup.preset, e.setup.params, e.setup.run_args) == (
        "clos",
        "quick",
        {"cycles": 5},
        (),
    )
    assert e.setup.impairments == (cap,)
