"""The sentence each step says about what it does on its pipeline's platform.

Core owns the wording so a tool draws it as given and holds no platform
knowledge. One table is keyed ``(step, deployer)``; a step falls back to its
``(step, None)`` row. Steps a platform does not need are not asked for.
"""

from __future__ import annotations

from .models import StepId

_FIRST_TEST = (
    "Pick the workload the smoke test runs; each fitting one is listed with what it still needs."
)
_SMOKE_DEPLOYED = "Smoke Test runs {workload} on the deployed lab; it passes when traffic flows."

#: {site} is the site path, or as "the site" when there is none.
_DOES: dict[tuple[StepId, str | None], str] = {
    ("shape", None): (
        "Choose what kind of lab this is; that writes its spec and, if it needs one, its site."
    ),
    ("first-test", None): _FIRST_TEST,
    ("details", None): "Fill in what the map marks missing or broken in {site}.",
    ("discover", "physical"): ("Discover reads the switches {site} names and writes {discovered}."),
    ("discover", None): ("Discover reads the equipment {site} names and writes {discovered}."),
    ("build", "containerlab"): (
        "Build turns {spec} into a containerlab topology, {bound}; nothing is started yet."
    ),
    ("build", "physical"): (
        "Build turns {spec} and {site} into {bound}, the switch configs; nothing is pushed yet."
    ),
    ("build", "nic-host"): (
        "Build turns {spec} and {site} into {bound}; nothing changes on the host yet."
    ),
    ("build", None): "Build turns {spec} and {site} into {bound}; nothing is changed yet.",
    ("deploy", "physical"): "Deploy pushes {bound} to the switches and writes {deployed}.",
    ("deploy", "nic-host"): ("Deploy sets up the host's NICs from {bound} and writes {deployed}."),
    ("deploy", None): "Deploy applies {bound} and writes {deployed}.",
    ("smoke", "containerlab"): (
        "Smoke Test starts the containers and runs {workload} between two hosts; "
        "it passes when traffic flows."
    ),
    ("smoke", None): _SMOKE_DEPLOYED,
}


def step_does(
    step: StepId,
    deployer: str,
    *,
    spec: str,
    site: str | None,
    bound: str,
    deployed: str,
    discovered: str,
    smoke_workload: str | None,
) -> str:
    """What ``step`` does on a pipeline whose platform is built by ``deployer``.

    Paths are relative to ``fabric/``, as ``Need.path`` renders them.
    ``smoke_workload`` is the one ready workload's qualified name, or None
    when there is not exactly one ("the first test").
    """
    template = _DOES.get((step, deployer)) or _DOES[(step, None)]
    return template.format(
        spec=spec,
        site=site or "the site",
        bound=bound,
        deployed=deployed,
        discovered=discovered,
        workload=smoke_workload or "the first test",
    )
