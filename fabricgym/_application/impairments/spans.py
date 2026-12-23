"""Firing records as OTLP spans (``SpanData``), so the stimulus sits beside the response.

One span per record in ``impairments.json``'s ``firings``: named
``impairment.<name>``, from the inject's start to the last action's end, with
an event per action. A failed inject (status ``inject_failed``) starts when
it was due, or at its restore for a manual one, with an ``inject_failed``
event carrying the error. A record with no actions (not fired, skipped) is a
zero-length span at its anchor, or at the session's close when no anchor
arrived (docs/site/contributing/design/impairments.md#records).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from fabricgym._domain.otel import SpanData, SpanEvent

if TYPE_CHECKING:
    from fabricgym._application.impairments.manager import FiringRecord
    from fabricgym._domain.impairments.spec import ImpairmentSpec

Attr = str | int | float | bool

_ACTIONS = ("inject", "restore", "verify")


def _value(v: Any) -> Attr:
    """OTLP span attributes here are scalars; anything else is its JSON text."""
    if isinstance(v, (str, int, float, bool)):
        return v
    return json.dumps(v, sort_keys=True, default=str)


def _flat(prefix: str, d: dict[str, Any]) -> dict[str, Attr]:
    return {f"{prefix}.{k}": _value(v) for k, v in d.items()}


def _status(r: "FiringRecord") -> str:
    if r.skipped_overlap:
        return "skipped_overlap"
    if r.skipped_after_cycle:
        return "skipped_after_cycle"
    if r.fired:
        return "fired"
    return "inject_failed" if r.inject_attempted() else "not_fired"


def _attributes(r: "FiringRecord", spec: "ImpairmentSpec") -> dict[str, Attr]:
    attrs: dict[str, Attr] = {
        "impairment.name": r.name,
        "impairment.kind": spec.kind,
        "impairment.status": _status(r),
        **_flat("impairment.target", spec.target),
        **_flat("impairment.params", spec.params),
    }
    if r.anchor:
        attrs["impairment.anchor.kind"] = r.anchor["kind"]
        attrs.update(_flat("impairment.anchor.levels", r.anchor.get("levels") or {}))
    if r.deviation_ns is not None:
        attrs["impairment.deviation_ns"] = r.deviation_ns
        attrs["impairment.outside_window"] = r.outside_window
    if r.cycle:
        attrs["impairment.cycle.index"] = r.cycle["index"]
    if r.cut_short:
        attrs["impairment.cut_short"] = True
    if r.batch:
        attrs["impairment.batch.id"] = r.batch["id"]
    if r.error:
        attrs["impairment.error"] = r.error
    if r.note:
        attrs["impairment.note"] = r.note
    return attrs


def _span(r: "FiringRecord", spec: "ImpairmentSpec", close_ns: int) -> SpanData:
    actions: list[tuple[str, dict[str, Any]]] = [
        (name, action) for name in _ACTIONS if (action := getattr(r, name))
    ]
    events: tuple[SpanEvent, ...] = tuple(
        SpanEvent(
            name,
            action["completed_ns"],
            {
                f"target.{target}.ok": bool(result.get("ok"))
                for target, result in (action.get("per_target") or {}).items()
            },
        )
        for name, action in actions
    )
    start: int
    if r.inject:
        start = r.inject["started_ns"]
    elif r.inject_attempted() and r.scheduled_ns is not None:
        start = r.scheduled_ns  # when the attempt was due, not when its anchor arrived
    elif r.inject_attempted() and actions:  # a manual attempt: its restore came right after
        start = actions[0][1]["started_ns"]
    elif r.anchor:
        start = r.anchor["observed_ns"]
    else:  # never anchored: placed when the session closed, never at the epoch
        start = close_ns
    if r.inject_attempted():
        events = (SpanEvent("inject_failed", start, {"error": r.error or ""}), *events)
    end = max([start, *(action["completed_ns"] for _, action in actions)])
    return SpanData(f"impairment.{r.name}", start, end, _attributes(r, spec), events)


def firing_spans(
    records: "list[FiringRecord]", specs: "dict[str, ImpairmentSpec]", *, close_ns: int
) -> list[SpanData]:
    """One span per record, in record order; ``close_ns`` places records with no time of their own."""
    return [_span(r, specs[r.name], close_ns) for r in records]
