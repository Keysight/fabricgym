"""Impairment declarations: what to change, where, and when."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

LIFECYCLE_ANCHORS: frozenset[str] = frozenset({"run_start", "trial_start", "trial_end"})


class Anchor(BaseModel):
    """An event a trigger waits for: a lifecycle event or a progress level label.

    Lifecycle anchors come from the orchestrator; progress anchors come from
    the workload's progress events and are accepted only when the workload
    declares a fidelity for that level in its ``event_fidelity``. A progress
    anchor fires each time its level takes a new value while every key in
    ``match`` holds.

    Since: v1.0.0
    """

    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: str = Field(
        description=(
            "The event: 'run_start', 'trial_start' or 'trial_end' (the last two on "
            "callback runs only), or a progress level label the workload reports, such "
            "as 'iteration', 'size' or 'epoch'."
        )
    )
    match: dict[str, int] = Field(
        default_factory=dict,
        description=(
            "Progress level values that must all hold for the anchor to match, such as "
            "{size: 3, iteration: 7}. Empty matches every new value of the level. A "
            "periodic trigger on a progress anchor must name the anchor's own level here."
        ),
    )


class Trigger(BaseModel):
    """When an impairment fires: ``offset`` s after ``anchor``, held ``hold`` s;
    with ``period``, again every ``period`` s (at most ``count`` firings).

    A trigger fires every time its anchor matches, so a ``trial_start``
    trigger fires once per repetition. A firing never outlives the scope its
    anchor arrived in (a trial, or the run): it is restored there even if
    ``hold`` has not expired. Timing misses never fail an accepted run; the
    firing's record notes its deviation and whether it fell outside
    ``tolerance``. Parsing rejects ``count`` without ``period``, ``period``
    without ``hold``, and ``hold >= period``.

    Since: v1.0.0
    """

    model_config = ConfigDict(extra="forbid", frozen=True)
    anchor: Anchor = Field(description="The event the trigger waits for.")
    offset: float = Field(
        default=0.0, ge=0, description="Seconds after the anchor at which the impairment fires."
    )
    hold: Optional[float] = Field(
        default=None,
        gt=0,
        description=(
            "Seconds the impairment stays applied before restore. None holds it until "
            "the anchor's scope ends: the trial, or the run. Required with 'period'."
        ),
    )
    tolerance: float = Field(
        gt=0,
        description=(
            "Allowed error in seconds on when the impairment takes effect. Validation "
            "requires it to cover the anchor's fidelity plus the adapter's actuation "
            "fidelity."
        ),
    )
    period: Optional[float] = Field(
        default=None,
        gt=0,
        description=(
            "Seconds between successive firings, measured from the previous firing's "
            "scheduled time so late actuations do not drift the cycle. None fires "
            "once per anchor match. Must exceed 'hold' by at least the adapter's "
            "actuation fidelity."
        ),
    )
    count: Optional[int] = Field(
        default=None,
        ge=1,
        description=(
            "Maximum firings in one periodic cycle. None repeats until the anchor's "
            "scope ends. Needs 'period'."
        ),
    )

    @model_validator(mode="after")
    def _periodic_rules(self) -> "Trigger":
        if self.count is not None and self.period is None:
            raise ValueError("count needs a period")
        if self.period is not None:
            if self.hold is None:
                raise ValueError("period needs a hold")
            if self.hold >= self.period:
                raise ValueError(
                    f"hold ({self.hold:g} s) must be shorter than period ({self.period:g} s)"
                )
        return self


class ImpairmentSpec(BaseModel):
    """One declared impairment. No ``trigger`` means fired by hand from a callback trial.

    An entry of an ``impairments:`` file, loaded with [`load_impairments_file`][].
    ``target`` and ``params`` are free-form here and checked by the kind's own
    ``validate``; core checks the trigger against the run.

    Example:
        ```yaml
        impairments:
          - name: link-flap
            kind: clab-link
            target: {node: leaf1, interface: eth1}
            trigger:
              anchor: {kind: iteration, match: {size: 3, iteration: 7}}
              offset: 0.02
              hold: 2.0
              tolerance: 0.25
        ```

    Since: v1.0.0
    """

    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str = Field(
        description=(
            "Unique within the file; names the impairment in records, warnings, the "
            "ledger, and the trial code that fires it by hand."
        )
    )
    kind: str = Field(
        description=(
            "A registered impairment kind: its name, such as 'clab-link', or "
            "'vendor.name' when the bare name is ambiguous."
        )
    )
    target: dict[str, Any] = Field(
        description=(
            "What is changed, in the shape the kind defines (for 'clab-link', node and "
            "interface). Two declarations of one kind may not share a target."
        )
    )
    params: dict[str, Any] = Field(
        default_factory=dict,
        description="How much to change it, in the shape the kind defines; empty for kinds with no values.",
    )
    trigger: Optional[Trigger] = Field(
        default=None,
        description=(
            "When it fires. None declares a manual impairment, fired by the trial code "
            "of a callback run; any other run rejects it."
        ),
    )


class _File(BaseModel):
    model_config = ConfigDict(extra="forbid")
    impairments: list[ImpairmentSpec]


def load_impairments_file(path: Path) -> list[ImpairmentSpec]:
    """Parse an ``impairments:`` YAML file; names must be unique.

    Checks only the file's own shape (fields, trigger rules, unique names).
    Whether the kinds exist and the targets and anchors fit the run is
    checked later, against the registry and the deployed topology.

    Args:
        path: The YAML file, whose top level holds one ``impairments:`` list
            of [`ImpairmentSpec`][] entries.

    Returns:
        The declarations in file order.

    Raises:
        ValueError: The YAML does not parse, does not match the schema, or
            repeats a name; the message starts with the path.

    Since: v1.0.0
    """
    try:
        parsed = _File.model_validate(yaml.safe_load(path.read_text()))
    except (ValidationError, yaml.YAMLError) as exc:
        raise ValueError(f"{path}: {exc}") from exc
    seen: set[str] = set()
    for spec in parsed.impairments:
        if spec.name in seen:
            raise ValueError(f"{path}: duplicate impairment name '{spec.name}'")
        seen.add(spec.name)
    return parsed.impairments
