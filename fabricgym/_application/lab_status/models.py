"""The models ``fabricgym lab status --json`` prints. Tools draw them as given."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

StepId = Literal["shape", "first-test", "details", "discover", "build", "deploy", "smoke"]

#: The steps of a pipeline, in order.
STEP_ORDER: tuple[StepId, ...] = (
    "shape",
    "first-test",
    "details",
    "discover",
    "build",
    "deploy",
    "smoke",
)


class Need(BaseModel):
    """One thing a pipeline needs: a file, an entry in a file, or a field.

    ``path`` is relative to the ``fabric/`` directory the file is (or would be)
    in; ``field`` is the referring field's slash path; ``scaffold`` is the
    argv (without the program name) that creates a missing file.
    """

    kind: str
    path: str | None
    state: Literal["present", "missing", "broken"]
    reason: str | None = None
    field: str | None = None
    scaffold: list[str] | None = None
    why: str | None = None
    """For a spec or site in no pipeline: why nothing uses it, when core knows (a site
    file on a platform that builds without one)."""


class Edge(BaseModel):
    """A reference from a field of one lab file to a file, or to an entry in one."""

    from_path: str
    field: str
    to_path: str | None
    to_entry: str | None = None
    resolved: bool


class Step(BaseModel):
    """One step of a pipeline's setup. ``action`` names a description command.

    ``reason`` says, for a ``next`` or ``blocked`` step, why the step itself is
    not done (``fabric build-status``'s reason for the build, say), beside the
    earlier step ``blocked_by`` names.
    """

    id: StepId
    state: Literal["done", "next", "blocked", "not-needed"]
    blocked_by: str | None = None
    action: str | None = None
    reason: str | None = None
    does: str | None = None
    """What the step does on this pipeline's platform; None for a not-needed step."""


class WorkloadFit(BaseModel):
    """A workload that can drive this pipeline's endpoints, and whether it can run now."""

    workload: str
    plugin: str | None
    declared_drives: bool
    """False when the workload declares no ``drives`` and fits Linux hosts by default."""
    has_smoke: bool
    ready: bool
    missing: list[Need]
    smoke_argv: list[str] | None


class SmokeStatus(BaseModel):
    """The newest smoke run of a pipeline, and whether it settles the smoke step."""

    run_id: str
    result_id: int | None
    workload: str
    completed: bool
    """The run finished and recorded no validation errors."""
    traffic: bool
    """The workload's traffic check says traffic flowed."""
    reason: str
    """Why the run does or does not count: the traffic check's reason, or what failed."""
    current_deploy: bool
    """The run ran on the deployed file's current deploy."""
    when: str
    """The run's timestamp, as its manifest records it."""


class PipelineStatus(BaseModel):
    """One fabric/site pair: its files, what it needs, its steps and its first tests."""

    fabric: str
    site: str
    platform: str
    """The site's ``where`` (the built-in local site's platform for ``local``)."""
    endpoint: str
    """The endpoint kind: a chassis kind, ``nic-host`` or ``linux-host``."""
    bound: str | None
    deployed: str | None
    needs: list[Need]
    steps: list[Step]
    first_test: list[WorkloadFit]
    smoke: SmokeStatus | None = None
    """The pipeline's newest smoke run, or None when it has none."""
    lab_type: str
    """The pipeline's lab type id: ``<platform>+<endpoint>``."""
    lab_type_title: str | None = None
    """The offered lab type's title, or None when no installed lab type matches."""


class NoLabType(BaseModel):
    """A lab that has no lab type yet, and why none can be read from it."""

    reason: str


class LabStatus(BaseModel):
    """Where one lab stands: its pipelines, every reference, and the files in no pipeline.

    ``no_lab_type`` is set when the lab has no pipeline and no spec of its own: a
    lab ``lab init`` may give a lab type. ``init_blockers`` says why ``lab init``
    may not run on it now, one plain line each, and is empty when it may.
    """

    format: Literal[2] = 2
    lab_dir: str
    pipelines: list[PipelineStatus]
    edges: list[Edge]
    unpaired: list[Need]
    no_lab_type: NoLabType | None = None
    init_blockers: list[str] = []
    """Why ``lab init`` may not run on this lab, one plain line each (the rule
    of ``lab_type_blockers``); empty when it may."""
    warnings: list[str] = []
    """Non-fatal problems, one plain line each: a workload plugin that failed to
    load, a lab file that does not parse."""
