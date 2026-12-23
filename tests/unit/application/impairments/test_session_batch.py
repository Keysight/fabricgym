"""inject_together / restore_together: a trial's manual impairments as one batch."""

from __future__ import annotations

import threading

import pytest

from fabricgym import impairments
from fabricgym._application.impairments.ledger import Ledger, Owner
from fabricgym._application.impairments.manager import ImpairmentError, ImpairmentManager
from fabricgym._application.impairments.session import (
    ImpairmentHandle,
    inject_together,
    restore_together,
)
from fabricgym._domain.impairments.spec import ImpairmentSpec
from tests.impairment_fakes import FakeClock, FakeImpairment, fake_definition

pytestmark = pytest.mark.unit


def _handles(tmp_path, names=("a", "b", "c"), sub="fabric"):
    clock = FakeClock()
    adapters = {n: FakeImpairment({"id": n}, clock=clock) for n in names}
    specs = [ImpairmentSpec(name=n, kind="fake", target={"id": n}) for n in names]
    ledger = Ledger(tmp_path / sub, "f")
    m = ImpairmentManager(
        specs,
        {n: fake_definition() for n in names},
        adapters,
        ledger,
        Owner.current("r"),
        clock,
    )
    return {n: ImpairmentHandle(n, m) for n in names}, m, adapters, ledger


def test_public_names():
    assert impairments.inject_together is inject_together
    assert impairments.restore_together is restore_together


def test_inject_together_injects_at_once_and_restore_together_restores(tmp_path):
    handles, m, adapters, ledger = _handles(tmp_path)
    barrier = threading.Barrier(3, timeout=5.0)
    for a in adapters.values():
        orig = a.inject
        a.inject = lambda orig=orig: (barrier.wait(), orig())[1]  # type: ignore[method-assign]
    inject_together(handles.values())
    assert m.held() == ["a", "b", "c"]
    assert len({r.batch["id"] for r in m.records() if r.batch}) == 1
    restore_together([handles["a"], handles["c"]])
    assert m.held() == ["b"]
    assert [e.name for e in ledger.entries()] == ["b"]


def test_inject_together_raises_naming_the_failed_one(tmp_path):
    handles, m, adapters, _ledger = _handles(tmp_path)
    adapters["b"].fail_inject = True
    with pytest.raises(ImpairmentError, match="impairment 'b' inject failed"):
        inject_together(handles.values())
    assert m.held() == ["a", "c"]


def test_handles_from_different_runs_are_refused(tmp_path):
    one, m1, _a1, _l1 = _handles(tmp_path, ("a",), sub="one")
    two, _m2, _a2, _l2 = _handles(tmp_path, ("b",), sub="two")
    with pytest.raises(ValueError, match="same run"):
        inject_together([one["a"], two["b"]])
    assert m1.held() == []


def test_no_handles_does_nothing(tmp_path):
    inject_together([])
    restore_together([])


@pytest.mark.parametrize("together", [inject_together, restore_together])
def test_a_handle_listed_twice_is_refused(tmp_path, together):
    handles, m, adapters, _ledger = _handles(tmp_path)
    m.fire("a")
    with pytest.raises(ValueError, match="listed twice"):
        together([handles["a"], handles["b"], handles["a"]])
    assert adapters["a"].calls == ["inject"] and adapters["b"].calls == []
