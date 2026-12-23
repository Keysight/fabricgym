"""``fabricgym.link_failure``: one callback-workload step per leaf-spine link
(docs/site/contributing/design/experiments.md#link-failure)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._methodologies.link_failure.methodology import (
    LinkFailureError,
    Location,
    Params,
    failure_locations,
    run_location,
)
from fabricgym._methodologies.values import (
    CallbackWorkload,
    Manifest,
    Methodology,
    Next,
    Preset,
    Step,
)
from fabricgym._reporting.slots import Slot

LOCATION_TAG = "link_failure.location"
"""The step's identity tag: the location's slug, which is also its slot id."""
LABEL_TAG = "failure_location"
"""Stamped by ``run_location``: the location's human label."""
WORKLOAD_KEY = "workload"
"""Where ``trials.run`` records ``workload_params`` in a run's manifest."""


class LinkFailureParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cycles: int = Field(20, ge=1, description="failure events per location")
    steady_per_cycle: int = Field(5, ge=1, description="steady iterations before each failure")
    nbytes: str = Field("8G", description="bytes per flow per iteration (iperf3 syntax)")
    inject_fraction: float = Field(
        0.5, gt=0.0, lt=1.0, description="fault at this fraction of the median steady JCT"
    )
    converge_timeout_s: float = Field(90.0, gt=0.0, description="seconds to wait for reconvergence")
    min_down_s: float = Field(
        1.0, ge=0.0, description="fail a run whose link was down for less than this"
    )
    locations: list[str] = Field(
        default_factory=list, description="location labels to fail (empty: every leaf-spine link)"
    )

    def trial_params(self) -> Params:
        return Params(**self.model_dump(exclude={"locations"}))


def _key(nbytes: Any, steady_per_cycle: Any, inject_fraction: Any) -> str:
    return f"{nbytes}|{steady_per_cycle}|{inject_fraction}"


def key(params: LinkFailureParams, target: Any) -> str:
    return _key(params.nbytes, params.steady_per_cycle, params.inject_fraction)


def _tags(manifest: Manifest) -> Mapping[str, Any]:
    return manifest.get("tags") or {}


def run_key(manifest: Manifest) -> str | None:
    if LOCATION_TAG not in _tags(manifest):
        return None
    w = manifest.get(WORKLOAD_KEY) or {}
    return _key(w.get("nbytes"), w.get("steady_per_cycle"), w.get("inject_fraction"))


def _order(label: str) -> tuple[str, ...]:
    """(leaf, interface) from ``leaf:interface->spine``: ``failure_locations``'s order."""
    node, _, rest = label.partition(":")
    return (node, rest.partition("->")[0])


def _slot(location: Location) -> Slot:
    return Slot(location.slug, location.label, "pick", _order(location.label))


def slot(manifest: Manifest) -> Slot | None:
    tags = _tags(manifest)
    slug = tags.get(LOCATION_TAG)
    if not slug:
        return None
    label = str(tags.get(LABEL_TAG) or slug)
    return Slot(str(slug), label, "pick", _order(label) if LABEL_TAG in tags else ())


def label(manifest: Manifest) -> str:
    w = manifest.get(WORKLOAD_KEY) or {}
    return f"Link failure, {w.get('nbytes')} per flow"


def _named(params: LinkFailureParams, topology: DeployedTopology) -> list[Location]:
    locations = failure_locations(topology)
    if not params.locations:
        return locations
    return [loc for loc in locations if loc.label in params.locations]


def requires(params: LinkFailureParams, topology: DeployedTopology) -> list[str]:
    if topology.platform != "containerlab":
        return [
            f"link failure needs a containerlab fabric (it fails links with clab-link); "
            f"{topology.name} is on {topology.platform}"
        ]
    locations = failure_locations(topology)
    if not locations:
        return [f"{topology.name} has no leaf-spine link to fail"]
    known = {loc.label for loc in locations}
    return [
        f"{topology.name} has no location {name!r}; choose from {', '.join(sorted(known))}"
        for name in params.locations
        if name not in known
    ]


def discover(params: LinkFailureParams, target: Any) -> list[Location]:
    return _named(params, target.topology)


def plan(params: LinkFailureParams, facts: list[Location], done: Any) -> Next:
    return Next(
        tuple(
            Step(
                loc.slug,
                _slot(loc),
                {LOCATION_TAG: loc.slug},
                CallbackWorkload("location", {"location": loc.label}),
            )
            for loc in facts
        ),
        complete=True,
    )


def _run_location_workload(ctx: Any, args: Mapping[str, Any]) -> None:
    topology = ctx.target.topology
    wanted = args["location"]
    location = next((loc for loc in failure_locations(topology) if loc.label == wanted), None)
    if location is None:
        raise LinkFailureError(f"{topology.name} has no failure location {wanted!r}")
    run_location(topology, location, ctx.params.trial_params(), run_trials=ctx.run_trials)


def _cap(node: str, interface: str) -> dict[str, Any]:
    return {
        "name": f"cap-{node}-{interface}",
        "kind": "clab-rate",
        "target": {"node": node, "interface": interface},
        "params": {"rate": "1gbit"},
        "trigger": {"anchor": {"kind": "run_start"}, "tolerance": 1.0},
    }


README_DEMO = Preset(
    name="readme-demo",
    title="Cut one cable (README demo)",
    description=(
        "Caps every leaf-spine link at 1 Gbit, then cuts leaf1's link to spine2 "
        "a fifth of the way into a collective, 5 times; about 3 minutes."
    ),
    params={
        "nbytes": "250M",
        "inject_fraction": 0.2,
        "cycles": 5,
        "locations": ["leaf1:eth2->spine2"],
    },
    impairments=tuple(
        _cap(node, interface)
        for node in ("leaf1", "leaf2", "spine1", "spine2")
        for interface in ("eth1", "eth2")
    ),
    fabric="examples/link-failure-clos.yaml",
)


METHODOLOGY: Methodology[LinkFailureParams, list[Location]] = Methodology(
    id="fabricgym.link_failure",
    title="Link failure during a live collective",
    params=LinkFailureParams,
    key=key,
    run_key=run_key,
    slot=slot,
    label=label,
    plan=plan,
    requires=requires,
    discover=discover,
    callback_workloads={"location": _run_location_workload},
    presets=(README_DEMO,),
    report="fabricgym.link_failure",
)
