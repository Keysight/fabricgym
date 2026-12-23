import pytest

from fabricgym import methodologies as ex
from fabricgym import reporting
from tests.unit.methodologies.helpers import P, make_methodology, make_slot


@pytest.mark.parametrize("tag", ["experiment", "fabricgym.methodology"])
def test_step_refuses_reserved_tags(tag):
    with pytest.raises(ex.MethodologyError, match=f"tag '{tag}' is stamped by core"):
        ex.Step("s1", make_slot(), {tag: "x"}, ex.RegisteredWorkload("traffic"))


def test_step_rejects_malformed_tags():
    run = ex.RegisteredWorkload("traffic")
    with pytest.raises(ex.MethodologyError, match="comma"):
        ex.Step("s1", make_slot(), {"k": "a,b"}, run)
    with pytest.raises(ex.MethodologyError, match="name"):
        ex.Step("bad name", make_slot(), {}, run)


def test_next_rejects_duplicate_step_names():
    s = ex.Step("s1", make_slot(), {}, ex.RegisteredWorkload("traffic"))
    with pytest.raises(ex.MethodologyError, match="s1"):
        ex.Next((s, s), complete=True)


def test_done_lookup_is_empty_for_unknown_slot():
    run = ex.DoneRun("r1", __import__("pathlib").Path("/x"), {})
    done = ex.Done({"a": [run]})
    assert done["a"] == (run,)
    assert done["missing"] == ()
    assert list(done) == [run]
    assert len(done) == 1


def test_step_round_trips_through_a_dict():
    step = ex.Step(
        "t3-power-200",
        reporting.Slot("t3-200", "T3 200 W", "pick", (3, -200)),
        {"rackval.test": "t3"},
        ex.CallbackWorkload("location", {"location": "leaf1-spine1"}),
        ({"name": "x", "kind": "clab-link", "target": {}},),
    )
    assert ex.step_from_dict(ex.step_to_dict(step)) == step
    wl = ex.Step("w", make_slot(), {}, ex.RegisteredWorkload("acme", ("--config", "a.yaml")))
    assert ex.step_from_dict(ex.step_to_dict(wl)) == wl


def test_trial_args_must_be_json():
    with pytest.raises(ex.MethodologyError, match="JSON"):
        ex.CallbackWorkload("e", {"x": object()})


def test_methodology_validates_its_shape():
    with pytest.raises(ex.MethodologyError, match="id"):
        make_methodology(id="has space")
    with pytest.raises(ex.MethodologyError, match="params"):
        make_methodology(params=dict)


@pytest.mark.parametrize("args", [("--tags", "x=y"), ("--tags=x=y",)])
def test_workload_run_refuses_tags(args):
    with pytest.raises(ex.MethodologyError, match="would replace them"):
        ex.RegisteredWorkload("traffic", args)


def test_step_from_dict_reports_a_bad_slot_policy_as_a_methodology_error():
    data = ex.step_to_dict(ex.Step("s1", make_slot(), {}, ex.RegisteredWorkload("traffic")))
    data["slot"]["policy"] = "bogus"
    with pytest.raises(ex.MethodologyError, match="step 's1'.*policy"):
        ex.step_from_dict(data)


def test_resolve_defaults_to_as_given():
    params = P()
    assert make_methodology().resolve(params, None) is params
    assert ex.as_given(params, None) is params


def test_validate_default_returns_no_problems():
    assert make_methodology().validate(P(), None) == []
    assert ex.no_problems(None, None) == []


def test_problem_slot_defaults_to_none():
    assert ex.Problem("x").slot is None
    assert ex.Problem("x", slot="s").slot == "s"


def test_step_kind_names():
    from fabricgym.methodologies import CallbackWorkload, RegisteredWorkload

    def f(ctx, args):
        return None

    assert make_methodology(callback_workloads={"x": f}).callback_workloads == {"x": f}
    # A step dict as an earlier release wrote it to steps/<name>.json.
    old = {
        "name": "s1",
        "slot": {"id": "v-1", "label": "V", "policy": "pick", "order": []},
        "tags": {},
        "run": {"kind": "trial", "entry": "x", "args": {"k": 1}},
        "impairments": [],
    }
    step = ex.step_from_dict(old)
    assert step.run == CallbackWorkload("x", {"k": 1})
    assert ex.step_to_dict(step) == old
    old["run"] = {"kind": "workload", "workload": "traffic", "args": ["-t", "1"]}
    assert ex.step_from_dict(old).run == RegisteredWorkload("traffic", ("-t", "1"))
