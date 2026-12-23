"""Grouping runs into experiments and filling their slots by policy
(docs/site/contributing/design/experiments.md#grouping)."""

from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from fabricgym._methodologies.events import EventLog
from fabricgym._methodologies.grouping import SelectionError, group_experiments
from fabricgym._methodologies.registry import MethodologyRegistry
from fabricgym._methodologies.values import (
    EXPERIMENT_TAG,
    METHODOLOGY_TAG,
)
from fabricgym._reporting.slots import Slot
from tests.unit.methodologies.demo_methodology import demo_methodology, demo_slot

pytestmark = pytest.mark.unit


@dataclass
class R:
    """The three things grouping reads off a catalog entry."""

    run_id: str
    manifest: dict | None
    state: str = "finished"


def run(run_id, *, rig="rig-a", step=None, kind="base", start=None, state="finished", **tags):
    tags = {
        "demo.rig": rig,
        "demo.kind": kind,
        METHODOLOGY_TAG: "demo.m",
        EXPERIMENT_TAG: "e1",
        **tags,
    }
    if step is not None:
        tags["demo.step"] = step
    manifest = {"tags": tags, "timing": {"start_time": start or f"2026-10-01T{run_id[-2:]}:00:00"}}
    return R(run_id, manifest, state)


DEMO = demo_methodology()


def group_runs(methodologies, runs):
    """The experiments among ``runs``; there are no records under this root."""
    found = MethodologyRegistry()
    for m in methodologies:
        found.register(m)
    return group_experiments(found, runs, Path("no-such-results-root"))


def test_groups_by_experiment_tag_and_methodology():
    runs = [
        run("r-01", **{EXPERIMENT_TAG: "e1"}),
        run("r-02", **{EXPERIMENT_TAG: "e1"}),
        run("r-03", **{EXPERIMENT_TAG: "e1", METHODOLOGY_TAG: "other"}),
    ]
    found = group_runs([DEMO], runs)
    (group,) = [g for g in found if g.methodology is DEMO]
    assert group.name == "e1"
    assert [m.run_id for m in group.members] == ["r-02", "r-01"]
    (stranger,) = [g for g in found if g.methodology is None]  # the other methodology's run
    assert stranger.methodology_id == "other" and [m.run_id for m in stranger.members] == ["r-03"]


def test_a_methodology_without_a_report_still_forms_groups():
    (group,) = group_runs([demo_methodology(report=None)], [run("r-01")])
    assert group.methodology.report is None


def test_runs_of_one_identity_form_one_group_with_ordered_slots():
    runs = [
        run("r-01"),
        run("r-02"),
        run("r-03", kind="step", step=300),
        run("r-04", kind="step", step=200),
        run("r-05", kind="other"),  # of the methodology, in no slot
    ]
    (group,) = group_runs([DEMO], runs)
    assert group.methodology is DEMO and group.name == "e1" and group.identity == "rig-a"
    assert group.label == "rig rig-a"
    assert [f.slot.id for f in group.slots] == ["base", "step-300", "step-200"]
    assert [m.run_id for m in group.slots[0].candidates] == ["r-02", "r-01"]  # newest first
    assert [m.run_id for m in group.unslotted] == ["r-05"]
    assert len(group.members) == 5


def test_a_run_the_identity_rejects_is_not_in_any_group():
    stranger = R("x-01", {"tags": {"other": "1"}})
    assert group_runs([DEMO], [stranger, run("r-01")])[0].identity == "rig-a"
    assert len(group_runs([DEMO], [stranger])) == 0


def test_the_experiment_tag_separates_occasions_and_identity_still_splits_a_reused_tag():
    runs = [
        run("r-01", **{EXPERIMENT_TAG: "oct"}),
        run("r-02", **{EXPERIMENT_TAG: "dec"}),
        run("r-03", **{EXPERIMENT_TAG: "dec"}, rig="rig-b"),  # the tag reused on another rig
        run("r-04", **{EXPERIMENT_TAG: None}),  # untagged: in no experiment
    ]
    groups = {(g.name, g.identity): g for g in group_runs([DEMO], runs)}
    assert set(groups) == {("oct", "rig-a"), ("dec", "rig-a"), ("dec", "rig-b")}
    assert len({g.key for g in groups.values()}) == 3
    # keys are stable: the same runs group under the same keys again
    again = {(g.name, g.identity): g.key for g in group_runs([DEMO], runs)}
    assert again == {k: g.key for k, g in groups.items()}


def test_experiments_are_ordered_by_their_start_newest_first():
    runs = [
        run("r-01", rig="rig-a", start="2026-10-01T10:00:00"),
        run("r-02", rig="rig-b", start="2026-10-03T10:00:00"),
        run("r-03", rig="rig-a", start="2026-10-02T10:00:00"),
    ]
    assert [g.identity for g in group_runs([DEMO], runs)] == ["rig-b", "rig-a"]


def test_defaults_pick_the_newest_finished_run_and_combine_all():
    runs = [
        run("r-01"),
        run("r-02"),
        run("r-03", kind="step", step=200),
        run("r-04", kind="step", step=200),  # a rerun: newer
        run("r-05", kind="step", step=200, state="live"),  # newest, but not finished
        run("r-06", state="incomplete"),
    ]
    (group,) = group_runs([DEMO], runs)
    step = next(f for f in group.slots if f.slot.id == "step-200")
    assert [m.run_id for m in step.candidates] == ["r-04", "r-03"]
    assert [m.run_id for m in step.others] == ["r-05"]
    assert group.choose() == ["r-02", "r-01", "r-04"]  # slot order, then newest first


def test_overrides_pick_another_candidate_and_drop_a_combined_run():
    runs = [
        run("r-01"),
        run("r-02"),
        run("r-03", kind="step", step=200),
        run("r-04", kind="step", step=200),
    ]
    (group,) = group_runs([DEMO], runs)
    assert group.choose(picks={"step-200": "r-03"}, drops={"r-01"}) == ["r-02", "r-03"]


@pytest.mark.parametrize(
    ("picks", "drops", "message"),
    [
        ({"step-200": "r-01"}, set(), "r-01"),  # a baseline run is not a step-200 candidate
        ({"nope": "r-03"}, set(), "nope"),  # no such slot
        ({"base": "r-01"}, set(), "combine"),  # a combine slot is not picked
        ({}, {"r-03"}, "pick"),  # a picked run is not dropped
        ({}, {"r-99"}, "r-99"),  # not in the group
    ],
)
def test_an_override_that_does_not_fit_names_what_is_wrong(picks, drops, message):
    (group,) = group_runs([DEMO], [run("r-01"), run("r-03", kind="step", step=200)])
    with pytest.raises(SelectionError, match=message):
        group.choose(picks=picks, drops=drops)


def test_a_slot_with_no_finished_run_chooses_nothing():
    (group,) = group_runs([DEMO], [run("r-01"), run("r-02", kind="step", step=200, state="live")])
    assert group.choose() == ["r-01"]


def test_a_callable_that_raises_leaves_out_only_that_run():
    def picky(manifest):
        if manifest["tags"].get("demo.step") == 999:
            raise RuntimeError("cannot read this one")
        return demo_slot(manifest)

    broken = demo_methodology(slot=picky)
    (group,) = group_runs([broken], [run("r-01"), run("r-02", kind="step", step=999)])
    assert [m.run_id for m in group.members] == ["r-01"]


def test_a_run_key_that_raises_leaves_out_only_that_run(caplog):
    def picky(manifest):
        if manifest["tags"]["demo.rig"] == "rig-bad":
            raise RuntimeError("cannot key this one")
        return manifest["tags"]["demo.rig"]

    broken = replace(DEMO, run_key=picky)
    with caplog.at_level("WARNING"):
        (group,) = group_runs([broken], [run("r-01"), run("r-02", rig="rig-bad")])
    assert [m.run_id for m in group.members] == ["r-01"]
    assert "could not read run 'r-02'" in caplog.text


def test_a_label_that_raises_labels_the_group_by_its_identity(caplog):
    def boom(manifest):
        raise RuntimeError("no label")

    with caplog.at_level("WARNING"):
        (group,) = group_runs([replace(DEMO, label=boom)], [run("r-01")])
    assert group.label == "rig-a" and [m.run_id for m in group.members] == ["r-01"]
    assert "could not label a group" in caplog.text


def test_slot_orders_that_do_not_compare_sort_by_id_and_spare_other_methodologies(caplog):
    def mixed(manifest):
        if manifest["tags"]["demo.kind"] == "base":
            return Slot("z-base", "Baseline", "combine", ("x",))
        return Slot("a-step", "Step", "pick", (1,))

    broken = demo_methodology("demo.mixed", slot=mixed)
    runs = [
        run("r-01"),
        run("r-02", kind="step", step=100),
        run("r-03", **{METHODOLOGY_TAG: "demo.mixed"}),
        run("r-04", kind="step", step=100, **{METHODOLOGY_TAG: "demo.mixed"}),
    ]
    with caplog.at_level("WARNING"):
        groups = {g.methodology.id: g for g in group_runs([DEMO, broken], runs)}
    assert set(groups) == {"demo.m", "demo.mixed"}
    assert [f.slot.id for f in groups["demo.mixed"].slots] == ["a-step", "z-base"]
    assert "slot orders do not compare" in caplog.text


def test_runs_without_a_manifest_are_skipped():
    (group,) = group_runs([DEMO], [run("r-01"), R("r-02", None, "live")])
    assert [m.run_id for m in group.members] == ["r-01"]


# --- experiments: derived from runs, records and plan events -------------------------


def registry(*methodologies):
    found = MethodologyRegistry()
    for m in methodologies:
        found.register(m)
    return found


def record(root, name, *, methodology="demo.m", created="2026-10-01T00:00:00Z", plan=None):
    """A record file (only the fields grouping reads) and, with ``plan``, a plan event."""
    directory = root / "experiments" / name
    directory.mkdir(parents=True)
    (directory / "experiment.yaml").write_text(
        f"methodology: {methodology}\nexperiment: {name}\ntarget: t\ncreated: {created}\nparams: {{}}\n"
    )
    if plan is not None:
        slots, complete, key = plan
        EventLog(directory / "experiment.jsonl").append(
            "plan", slots=list(slots), complete=complete, key=key
        )


def experiments(tmp_path, runs, *methodologies):
    return group_experiments(registry(*(methodologies or (DEMO,))), runs, tmp_path)


def e1(**kw):
    return run(**kw, **{EXPERIMENT_TAG: "e1"})


def test_record_without_runs_is_created(tmp_path):
    record(tmp_path, "e1", plan=(["base"], True, ""))
    (exp,) = experiments(tmp_path, [])
    assert (exp.name, exp.status, exp.has_record, exp.members, exp.start) == (
        "e1",
        "created",
        True,
        (),
        "",
    )
    assert exp.methodology is DEMO and exp.identity == "" and exp.label == "e1"
    assert exp.planned == ("base",)
    assert exp.setup is not None
    assert exp.setup.path == tmp_path / "experiments" / "e1" / "experiment.yaml"


def test_record_with_runs_is_not_duplicated(tmp_path):
    record(tmp_path, "e1")
    (exp,) = experiments(tmp_path, [e1(run_id="r-01")])
    assert exp.has_record and exp.status != "created" and exp.identity == "rig-a"


def test_running_when_any_member_is_live(tmp_path):
    record(tmp_path, "e1", plan=(["base"], True, "rig-a"))
    runs = [e1(run_id="r-01"), e1(run_id="r-02", state="live")]
    assert experiments(tmp_path, runs)[0].status == "running"


def test_failed_when_the_newest_member_is_incomplete(tmp_path):
    runs = [e1(run_id="r-01"), e1(run_id="r-02", state="incomplete")]
    assert experiments(tmp_path, runs)[0].status == "failed"
    runs = [e1(run_id="r-01", state="incomplete"), e1(run_id="r-02")]
    assert experiments(tmp_path, runs)[0].status == "complete"


def test_failed_takes_precedence_over_partial(tmp_path):
    # the plan is not complete and a planned slot is empty, but the newest run failed
    record(tmp_path, "e1", plan=(["base", "step-200"], False, "rig-a"))
    runs = [e1(run_id="r-01"), e1(run_id="r-02", kind="step", step=200, state="incomplete")]
    assert experiments(tmp_path, runs)[0].status == "failed"


def test_complete_when_the_plan_is_complete_and_every_slot_is_filled(tmp_path):
    record(tmp_path, "e1", plan=(["base"], True, "rig-a"))
    (exp,) = experiments(tmp_path, [e1(run_id="r-01")])
    assert exp.status == "complete" and exp.plan_complete


def test_partial_when_a_planned_slot_has_no_finished_run(tmp_path):
    record(tmp_path, "e1", plan=(["base", "step-200"], True, "rig-a"))
    assert experiments(tmp_path, [e1(run_id="r-01")])[0].status == "partial"


def test_partial_when_the_plan_is_not_complete(tmp_path):
    record(tmp_path, "e1", plan=(["base"], False, "rig-a"))
    assert experiments(tmp_path, [e1(run_id="r-01")])[0].status == "partial"


def test_a_slot_filled_only_by_unfinished_runs_does_not_count(tmp_path):
    record(tmp_path, "e1", plan=(["base"], True, "rig-a"))
    # an older incomplete run, then a newer finished one in another slot: not failed
    runs = [e1(run_id="r-01", state="incomplete"), e1(run_id="r-02", kind="step", step=200)]
    assert experiments(tmp_path, runs)[0].status == "partial"


def test_hand_tagged_is_complete_when_nothing_live_or_failed(tmp_path):
    (exp,) = experiments(tmp_path, [e1(run_id="r-01")])
    assert not exp.has_record and exp.planned is None and exp.status == "complete"


def test_plan_event_attaches_by_key(tmp_path):
    record(tmp_path, "e1", plan=(["base", "step-200"], True, "rig-a"))
    runs = [e1(run_id="r-01", rig="rig-a"), e1(run_id="r-02", rig="rig-b")]
    found = {x.identity: x for x in experiments(tmp_path, runs)}
    assert found["rig-a"].planned == ("base", "step-200")
    assert found["rig-b"].planned is None and found["rig-b"].status == "complete"
    assert found["rig-b"].has_record


def test_a_plan_event_whose_key_matches_no_group_attaches_nowhere(tmp_path):
    record(tmp_path, "e1", plan=(["base", "step-200"], False, "rig-z"))
    (exp,) = experiments(tmp_path, [e1(run_id="r-01", rig="rig-a")])
    # the record is the group's, not a second created experiment carrying the plan
    assert exp.identity == "rig-a" and exp.has_record
    assert exp.planned is None and [f.slot.id for f in exp.slots] == ["base"]
    assert exp.status == "complete"


def test_unfilled_planned_slot_is_listed(tmp_path):
    record(tmp_path, "e1", plan=(["base", "step-200"], True, "rig-a"))
    (exp,) = experiments(tmp_path, [e1(run_id="r-01")])
    assert [f.slot.id for f in exp.slots] == ["base", "step-200"]
    empty = exp.slots[1]
    assert empty.candidates == () and empty.slot.label == "step-200"


def test_uninstalled_methodology_is_listed_without_slots(tmp_path):
    runs = [e1(run_id="r-01", **{METHODOLOGY_TAG: "gone.m"})]
    (exp,) = experiments(tmp_path, runs)
    assert exp.methodology is None and exp.methodology_id == "gone.m"
    assert (exp.identity, exp.slots, exp.label) == ("", (), "e1")
    assert [m.run_id for m in exp.members] == ["r-01"]


def test_runs_without_an_experiment_tag_belong_to_none(tmp_path):
    assert experiments(tmp_path, [run("r-01", **{EXPERIMENT_TAG: None})]) == []


def test_a_record_that_does_not_parse_is_logged_and_skipped(tmp_path, caplog):
    (tmp_path / "experiments" / "bad").mkdir(parents=True)
    (tmp_path / "experiments" / "bad" / "experiment.yaml").write_text(": : :\n- [")
    assert experiments(tmp_path, []) == []
    assert "bad" in caplog.text


def test_a_record_without_created_is_logged_and_skipped(tmp_path, caplog):
    (tmp_path / "experiments" / "nodate").mkdir(parents=True)
    (tmp_path / "experiments" / "nodate" / "experiment.yaml").write_text(
        "methodology: demo.m\nexperiment: nodate\ntarget: t\nparams: {}\n"
    )
    record(tmp_path, "dated")
    with caplog.at_level("WARNING"):
        assert [x.name for x in experiments(tmp_path, [])] == ["dated"]
    assert "nodate" in caplog.text and "created" in caplog.text


def test_experiments_without_a_start_come_first_then_newest_start(tmp_path):
    record(tmp_path, "old", created="2026-10-01T00:00:00Z")
    record(tmp_path, "new", created="2026-10-05T00:00:00Z")
    runs = [
        run("r-01", **{EXPERIMENT_TAG: "a"}),
        run("r-02", **{EXPERIMENT_TAG: "b"}),
    ]
    assert [x.name for x in experiments(tmp_path, runs)] == ["new", "old", "b", "a"]


def test_a_record_backed_experiment_carries_its_setup(tmp_path):
    directory = tmp_path / "experiments" / "e1"
    directory.mkdir(parents=True)
    (directory / "experiment.yaml").write_text(
        "methodology: demo.m\nexperiment: e1\ntarget: clos\nrun_args: [--quiet]\n"
        "preset: quick\nimpairments:\n- {name: cap, kind: clab-rate, params: {rate: 1gbit}}\n"
        "created: 2026-10-01T00:00:00Z\nparams: {cycles: 5}\n"
    )
    (created,) = experiments(tmp_path, [])
    (ran,) = experiments(tmp_path, [e1(run_id="r-01")])
    for exp in (created, ran):
        assert exp.setup is not None
        assert (exp.setup.target, exp.setup.preset, exp.setup.run_args) == (
            "clos",
            "quick",
            ("--quiet",),
        )
        assert exp.setup.params == {"cycles": 5}
        assert exp.setup.impairments == (
            {"name": "cap", "kind": "clab-rate", "params": {"rate": "1gbit"}},
        )


def test_an_experiment_with_no_record_has_no_setup():
    (exp,) = group_runs([DEMO], [run("r-01")])
    assert exp.setup is None


def test_a_record_with_no_preset_or_impairments_has_empty_ones(tmp_path):
    record(tmp_path, "e1")
    (exp,) = experiments(tmp_path, [])
    assert exp.setup is not None
    assert (exp.setup.preset, exp.setup.impairments, exp.setup.run_args) == (None, (), ())
