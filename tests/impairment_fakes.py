"""Fakes for impairment tests: a controllable clock and adapter."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fabricgym._domain.impairments.registry import (
    ActionRecord,
    ImpairmentContext,
    ImpairmentDefinition,
)


class FakeClock:
    def __init__(self, start_ns: int = 1_000_000_000_000) -> None:
        self.now = start_ns

    def now_ns(self) -> int:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += int(seconds * 1e9)


@dataclass
class FakeImpairment:
    target: dict[str, Any]
    clock: FakeClock | None = None
    fail_inject: bool = False
    fail_restore: bool = False
    fail_verify: bool = False
    restore_s: float = 0.0
    calls: list[str] = field(default_factory=list)
    impaired: bool = False
    prepare_calls: int = 0

    def _rec(self, what: str) -> ActionRecord:
        t = self.clock.now_ns() if self.clock else 0
        self.calls.append(what)
        return ActionRecord(started_ns=t, completed_ns=t, detail=what)

    def prepare(self) -> None:
        self.prepare_calls += 1

    def inject(self) -> ActionRecord:
        if self.fail_inject:
            self.calls.append("inject!")
            raise RuntimeError("inject failed")
        self.impaired = True
        return self._rec("inject")

    def restore(self) -> ActionRecord:
        if self.fail_restore:
            self.calls.append("restore!")
            raise RuntimeError("restore failed")
        if self.clock and self.restore_s:
            self.clock.advance(self.restore_s)
        self.impaired = False
        return self._rec("restore")

    def verify(self) -> ActionRecord:
        if self.fail_verify:
            self.calls.append("verify!")
            raise RuntimeError("verify timed out")
        return self._rec("verify")

    def restore_spec(self) -> dict[str, Any]:
        return {"target": self.target}


def fake_definition(
    *,
    actuation: float = 0.001,
    adapters: dict[str, FakeImpairment] | None = None,
    preflight_errors: list[str] | None = None,
) -> ImpairmentDefinition:
    """A 'fake' kind whose adapters are kept in ``adapters`` by target id."""
    store = adapters if adapters is not None else {}

    def factory(spec, _ctx: ImpairmentContext) -> FakeImpairment:
        return store.setdefault(spec.target.get("id", "x"), FakeImpairment(dict(spec.target)))

    def from_spec(spec: dict, _creds=None) -> FakeImpairment:
        return store.setdefault(spec["target"].get("id", "x"), FakeImpairment(spec["target"]))

    return ImpairmentDefinition(
        vendor="tests",
        name="fake",
        description="test double",
        actuation_fidelity_s=actuation,
        verify_timeout_s=1.0,
        validate=lambda spec, _topo: [] if "id" in spec.target else ["target needs 'id'"],
        adapter_factory=factory,
        from_restore_spec=from_spec,
        preflight=(lambda _spec, _ctx: list(preflight_errors)) if preflight_errors else None,
    )
