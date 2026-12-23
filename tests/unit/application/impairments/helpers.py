"""Shared helpers for the impairment manager and scheduler tests."""

from __future__ import annotations

from fabricgym._application.impairments.ledger import Ledger, Owner
from fabricgym._application.impairments.manager import ImpairmentManager
from fabricgym._application.impairments.scheduler import Scheduler
from fabricgym._domain.impairments.spec import ImpairmentSpec
from tests.impairment_fakes import FakeClock, FakeImpairment, fake_definition


def setup_scheduler(tmp_path, trigger, **adapter_flags):
    clock = FakeClock()
    adapter = FakeImpairment({"id": "a"}, clock=clock, **adapter_flags)
    spec = ImpairmentSpec(name="a", kind="fake", target={"id": "a"}, trigger=trigger)
    mgr = ImpairmentManager(
        [spec],
        {"a": fake_definition()},
        {"a": adapter},
        Ledger(tmp_path / "fabric", "f"),
        Owner.current("r"),
        clock,
    )
    return Scheduler([spec], mgr), mgr, adapter, clock
