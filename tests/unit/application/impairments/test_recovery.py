import pytest

from fabricgym._application.impairments.ledger import Ledger, LedgerEntry, Owner
from fabricgym._application.impairments.manager import ImpairmentError
from fabricgym._application.impairments.recovery import forget, recover
from fabricgym._domain.impairments.registry import ImpairmentRegistry
from tests.impairment_fakes import FakeImpairment, fake_definition

pytestmark = pytest.mark.unit


def _setup(tmp_path, state, **flags):
    store: dict[str, FakeImpairment] = {"a": FakeImpairment({"id": "a"}, **flags)}
    reg = ImpairmentRegistry()
    reg.register(fake_definition(adapters=store))
    led = Ledger(tmp_path / "fabric", "f")
    led.add(LedgerEntry("a", "tests.fake", {"target": {"id": "a"}}, 1, Owner.current("r")))
    return led, reg, store["a"], (lambda _o: state)


def test_dead_owner_is_restored_and_cleared(tmp_path):
    led, reg, adapter, state = _setup(tmp_path, "dead")
    assert recover(led, reg, state_of=state) == ["a"]
    assert adapter.calls == ["restore", "verify"] and led.entries() == []


def test_live_owner_refused(tmp_path):
    led, reg, _a, state = _setup(tmp_path, "live")
    with pytest.raises(ImpairmentError, match="held by a live run"):
        recover(led, reg, state_of=state)


def test_other_host_needs_force(tmp_path):
    led, reg, adapter, state = _setup(tmp_path, "other_host")
    with pytest.raises(ImpairmentError, match="--force"):
        recover(led, reg, state_of=state)
    assert recover(led, reg, force=True, state_of=state) == ["a"]


def test_failed_restore_keeps_entry(tmp_path):
    led, reg, _a, state = _setup(tmp_path, "dead", fail_restore=True)
    with pytest.raises(ImpairmentError):
        recover(led, reg, state_of=state)
    assert [e.name for e in led.entries()] == ["a"]


def test_forget(tmp_path):
    led, _r, adapter, _s = _setup(tmp_path, "dead")
    forget(led, "a")
    assert led.entries() == [] and adapter.calls == []
    with pytest.raises(KeyError):
        forget(led, "a")


def test_corrupt_ledger_is_a_clear_impairment_error(tmp_path):
    led, reg, _a, state = _setup(tmp_path, "dead")
    led.path.write_text("entries: [1]\n")
    with pytest.raises(ImpairmentError, match="corrupt"):
        recover(led, reg, state_of=state)


def test_unregistered_kind_keeps_entry(tmp_path):
    led, _reg, _a, state = _setup(tmp_path, "dead")
    with pytest.raises(ImpairmentError, match="recovering 'a' failed"):
        recover(led, ImpairmentRegistry(), state_of=state)
    assert [e.name for e in led.entries()] == ["a"]


def test_find_ledgers_spans_hierarchies(tmp_path):
    from tests.fabric_paths_helpers import pinned_paths

    lib, lab = tmp_path / "lib", tmp_path / "lab"
    for d, n in ((lib, "x"), (lab, "y")):
        Ledger(d, n).add(LedgerEntry("a", "tests.fake", {}, 1, Owner.current("r")))
    from fabricgym._application.impairments.recovery import find_ledgers

    assert sorted(led.fabric_name for led in find_ledgers(pinned_paths(lib, lab))) == ["x", "y"]
