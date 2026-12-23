"""Link failure as core's built-in methodology ``fabricgym.link_failure``."""

from __future__ import annotations

from importlib.metadata import entry_points
from types import SimpleNamespace

import pydantic
import pytest

from fabricgym._methodologies.link_failure import methodology as lf
from fabricgym._methodologies.link_failure.definition import METHODOLOGY, LinkFailureParams
from fabricgym._methodologies.link_failure.methodology import failure_locations
from fabricgym._methodologies.target import Target
from tests.unit.methodologies.fixtures import deployed_two_hosts  # has leaf l1 - spine s1

pytestmark = pytest.mark.unit

WP_KEY = "workload"  # where trials.run records workload_params in the manifest


def test_one_trial_step_per_location():
    topo = deployed_two_hosts()
    params = LinkFailureParams()
    locs = failure_locations(topo)
    nxt = METHODOLOGY.plan(params, locs, None)
    assert [s.run.args["location"] for s in nxt.steps] == [loc.label for loc in locs]
    assert all(s.run.name == "location" for s in nxt.steps) and nxt.complete
    assert [s.slot.id for s in nxt.steps] == [loc.slug for loc in locs]
    assert [s.slot.label for s in nxt.steps] == [loc.label for loc in locs]
    assert all(s.slot.policy == "pick" for s in nxt.steps)
    assert [s.tags for s in nxt.steps] == [{"link_failure.location": loc.slug} for loc in locs]


def test_locations_param_filters_and_unknown_is_a_requirement_problem():
    topo = deployed_two_hosts()
    label = failure_locations(topo)[0].label
    assert METHODOLOGY.requires(LinkFailureParams(locations=[label]), topo) == []
    assert "nope" in " ".join(METHODOLOGY.requires(LinkFailureParams(locations=["nope"]), topo))


def test_discover_keeps_only_the_named_locations(tmp_path):
    topo = deployed_two_hosts()
    [loc] = failure_locations(topo)
    target = Target("t@lab", topo, tmp_path)
    assert METHODOLOGY.discover is not None
    assert METHODOLOGY.discover(LinkFailureParams(), target) == [loc]
    assert METHODOLOGY.discover(LinkFailureParams(locations=[loc.label]), target) == [loc]


def _manifest(step, params):
    return {
        "tags": {**dict(step.tags), "failure_location": step.run.args["location"]},
        WP_KEY: {
            "nbytes": params.nbytes,
            "steady_per_cycle": params.steady_per_cycle,
            "inject_fraction": params.inject_fraction,
            "cycles": params.cycles,
            "min_down_s": params.min_down_s,
        },
    }


def test_key_and_read_back_agree():
    params = LinkFailureParams()
    step = METHODOLOGY.plan(params, failure_locations(deployed_two_hosts()), None).steps[0]
    manifest = _manifest(step, params)
    assert METHODOLOGY.run_key(manifest) == METHODOLOGY.key(params, None)
    slot = METHODOLOGY.slot(manifest)
    assert slot == step.slot
    assert METHODOLOGY.run_key({"tags": {}}) is None
    assert METHODOLOGY.slot({"tags": {}}) is None


def test_incidental_params_stay_out_of_the_key():
    base = LinkFailureParams()
    assert METHODOLOGY.key(base, None) == METHODOLOGY.key(
        base.model_copy(update={"cycles": 3}), None
    )
    assert METHODOLOGY.key(base, None) != METHODOLOGY.key(
        base.model_copy(update={"nbytes": "4G"}), None
    )


def test_requires_a_containerlab_fabric_with_a_leaf_spine_link():
    topo = deployed_two_hosts()
    other = topo.model_copy(update={"platform": "physical"})
    assert "containerlab" in " ".join(METHODOLOGY.requires(LinkFailureParams(), other))
    # No leaf-spine link: drop the spine and the leaf's uplink to it.
    nodes = [n for n in topo.nodes if n.name != "s1"]
    leaf = next(n for n in nodes if n.name == "l1")
    leaf = leaf.model_copy(update={"interfaces": [i for i in leaf.interfaces if i.peer != "s1"]})
    bare = topo.model_copy(
        update={"nodes": [leaf if n.name == "l1" else n for n in nodes], "links": []}
    )
    assert "leaf-spine" in " ".join(METHODOLOGY.requires(LinkFailureParams(), bare))


@pytest.mark.parametrize(
    "bad",
    [{"cycles": 0}, {"steady_per_cycle": 0}, {"inject_fraction": 1.0}, {"min_down_s": -1}],
)
def test_params_validate_their_ranges(bad):
    with pytest.raises(pydantic.ValidationError, match=next(iter(bad))):
        LinkFailureParams(**bad)


def test_params_reject_unknown_fields():
    with pytest.raises(pydantic.ValidationError):
        LinkFailureParams.model_validate({"cycle": 1})


def test_it_names_its_report():
    assert METHODOLOGY.report == "fabricgym.link_failure"
    assert METHODOLOGY.id == "fabricgym.link_failure"


def test_it_is_registered_under_the_methodologies_group():
    [ep] = [e for e in entry_points(group="fabricgym.methodologies") if e.name == "link_failure"]
    assert ep.load() is METHODOLOGY


# --- run_location's seam -------------------------------------------------------


class _Ring:
    def __init__(self, ranks, *, nbytes):
        assert isinstance(nbytes, int)

    def start_servers(self):
        pass

    def stop_servers(self):
        pass


@pytest.fixture
def no_fabric(monkeypatch):
    """run_location without docker: no ring, no convergence polling."""
    monkeypatch.setattr(lf, "Ring", _Ring)
    monkeypatch.setattr(lf, "ring_hosts", lambda topology: [])
    monkeypatch.setattr(lf, "ring_ranks", lambda topology: [])
    monkeypatch.setattr(lf, "routers", lambda topology: [])
    monkeypatch.setattr(lf, "wait_converged", lambda *a, **k: None)


def test_run_location_through_a_given_run_trials_leaves_topology_and_storage_to_it(no_fabric):
    calls = []
    topo = deployed_two_hosts()
    [loc] = failure_locations(topo)
    params = lf.Params(cycles=1, steady_per_cycle=2)
    lf.run_location(topo, loc, params, runner=object(), run_trials=lambda t, **kw: calls.append(kw))
    [kw] = calls
    assert set(kw) == {"name", "repetitions", "tags", "workload_params", "impairments"}
    assert kw["name"] == f"link-failure-{loc.slug}" and kw["repetitions"] == 3
    assert kw["tags"] == {**lf.TAGS, "failure_location": loc.label}
    assert kw["impairments"] == [lf.impairment_spec(loc)]
    assert kw["workload_params"]["nbytes"] == params.nbytes


def test_run_location_without_run_trials_calls_trials_run_with_its_own_storage(
    no_fabric, monkeypatch
):
    calls = []
    monkeypatch.setattr(
        "fabricgym._application.trials.run_trials", lambda t, **kw: calls.append(kw)
    )
    topo = deployed_two_hosts()
    [loc] = failure_locations(topo)
    storage = object()
    lf.run_location(topo, loc, lf.Params(cycles=1), runner=object(), storage=storage)
    [kw] = calls
    assert kw["topology"] is topo and kw["storage"] is storage and kw["lab_dir"] is None


def test_the_callback_workload_resolves_the_location_and_uses_the_step_context(no_fabric, tmp_path):
    topo = deployed_two_hosts()
    [loc] = failure_locations(topo)
    calls = []
    ctx = SimpleNamespace(
        target=Target("t@lab", topo, tmp_path),
        params=LinkFailureParams(cycles=2, steady_per_cycle=1, locations=[loc.label]),
        run_trials=lambda trial, **kw: calls.append(kw),
    )
    METHODOLOGY.callback_workloads["location"](ctx, {"location": loc.label})
    [kw] = calls
    assert kw["repetitions"] == 4 and kw["tags"]["failure_location"] == loc.label
    with pytest.raises(lf.LinkFailureError, match="nope"):
        METHODOLOGY.callback_workloads["location"](ctx, {"location": "nope"})
