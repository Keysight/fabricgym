"""Reject impairment declarations a run cannot honour, before touching the fabric."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Optional

from fabricgym._domain.impairments.spec import LIFECYCLE_ANCHORS, ImpairmentSpec

if TYPE_CHECKING:
    from fabricgym._domain.fabric.deployed import DeployedTopology
    from fabricgym._domain.impairments.registry import ImpairmentRegistry

LIFECYCLE_FIDELITY_S = 0.005


class ImpairmentValidationError(ValueError):
    """Declarations or their targets failed validation; ``errors`` lists every problem.

    Since: v1.0.0
    """

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        """Every problem found, one message per line of the exception text, each
        prefixed with the impairment it concerns (``impairment 'name': ...``)."""
        super().__init__("impairments rejected:\n" + "\n".join(f"  - {e}" for e in errors))


def validate_impairments(
    specs: list[ImpairmentSpec],
    *,
    topology: "Optional[DeployedTopology]",
    registry: "ImpairmentRegistry",
    event_fidelity: dict[str, float],
    callback_run: bool,
    workload_name: Optional[str] = None,
) -> None:
    """Collect every problem and raise them together.

    With ``topology=None`` every topology-independent check still runs; only the
    adapter's own target check (which needs the deployed topology) is skipped.
    """
    errors: list[str] = []
    targets: dict[str, str] = {}
    workload = f"workload {workload_name}" if workload_name else "the workload"
    names: set[str] = set()
    for spec in specs:
        where = f"impairment '{spec.name}'"
        if spec.name in names:
            errors.append(f"{where}: another impairment has the same name")
        names.add(spec.name)
        from fabricgym._domain.fabric.builtin import is_reserved
        from fabricgym._domain.fabric.deployed import DeployedTopology

        if isinstance(topology, DeployedTopology) and is_reserved(topology.name):
            errors.append(
                f"{where}: impairments need a topology in a lab; localhost is for smoke runs"
            )
            continue
        try:
            defn = registry.get(spec.kind)
        except (KeyError, ValueError) as exc:
            errors.append(f"{where}: {exc.args[0]}")
            continue
        if topology is not None:
            errors.extend(f"{where}: {e}" for e in defn.validate(spec, topology))
        # Different kinds on one target are deliberately allowed (spec, validation).
        key = json.dumps({"kind": defn.qualified_name, "target": spec.target}, sort_keys=True)
        if key in targets:
            errors.append(f"{where}: same target as impairment '{targets[key]}'")
        targets.setdefault(key, spec.name)
        if spec.trigger is None:
            if not callback_run:
                errors.append(
                    f"{where}: has no trigger (manual), and only a callback run can fire "
                    f"a manual impairment"
                )
            continue
        kind = spec.trigger.anchor.kind
        if kind in LIFECYCLE_ANCHORS:
            if kind != "run_start" and not callback_run:
                errors.append(f"{where}: anchor '{kind}' exists only on callback runs")
                continue
            anchor_fid = LIFECYCLE_FIDELITY_S
        elif kind in event_fidelity:
            anchor_fid = event_fidelity[kind]
        else:
            errors.append(f"{where}: {workload} does not report '{kind}' (no event_fidelity)")
            continue
        total = anchor_fid + defn.actuation_fidelity_s
        if total > spec.trigger.tolerance:
            errors.append(
                f"{where}: anchor fidelity {anchor_fid} s + actuation fidelity "
                f"{defn.actuation_fidelity_s} s = {total:g} s exceeds tolerance "
                f"{spec.trigger.tolerance} s"
            )
        if spec.trigger.period is not None:
            assert spec.trigger.hold is not None  # Trigger enforces it
            gap = spec.trigger.period - spec.trigger.hold
            # Slack for float subtraction: 65.1 - 60.1 is 4.999999999999993, not 5.
            if gap < defn.actuation_fidelity_s - 1e-9:
                errors.append(
                    f"{where}: the gap between firings ({gap:g} s, period - hold) is shorter "
                    f"than restore can take to take effect ({defn.actuation_fidelity_s:g} s actuation)"
                )
            # One cycle per scope: a progress anchor must name its own level's
            # value, or it matches again and a second cycle's meaning is undefined.
            if kind not in LIFECYCLE_ANCHORS and kind not in spec.trigger.anchor.match:
                errors.append(
                    f"{where}: a periodic trigger on '{kind}' needs match: {{{kind}: N}}; "
                    "without it the anchor can match more than once a run and start more "
                    "than one cycle"
                )
    if errors:
        raise ImpairmentValidationError(errors)
