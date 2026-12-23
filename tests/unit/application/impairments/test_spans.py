"""Firing records as OTLP spans (docs/site/contributing/design/impairments.md#records)."""

from __future__ import annotations

import pytest

from fabricgym._application.impairments.manager import FiringRecord
from fabricgym._application.impairments.spans import firing_spans
from fabricgym._domain.impairments.spec import ImpairmentSpec
from tests.impairment_fakes import FakeImpairment

pytestmark = pytest.mark.unit

SPEC = ImpairmentSpec(
    name="cap", kind="gpu-power-cap", target={"hosts": ["h1"]}, params={"power_limit_w": 300}
)
CLOSE_NS = 1_000


def _action(start: int, end: int, **per_target: bool) -> dict:
    return {
        "started_ns": start,
        "completed_ns": end,
        "detail": "",
        "per_target": {
            t: {"started_ns": start, "completed_ns": end, "ok": ok, "detail": ""}
            for t, ok in per_target.items()
        },
    }


def _fired(**kw) -> FiringRecord:
    base: dict = {
        "name": "cap",
        "anchor": {"kind": "progress", "levels": {"epoch": 3}, "observed_ns": 5},
        "scheduled_ns": 10,
        "inject": _action(11, 12, h1=True),
        "restore": _action(20, 21, h1=True),
        "verify": _action(22, 23, h1=False),
        "deviation_ns": 2,
    }
    base.update(kw)
    return FiringRecord(**base)


def test_fired_span_covers_inject_to_verify():
    (span,) = firing_spans([_fired()], {"cap": SPEC}, close_ns=CLOSE_NS)
    assert (span.name, span.start_ns, span.end_ns) == ("impairment.cap", 11, 23)
    assert span.attributes["impairment.name"] == "cap"
    assert span.attributes["impairment.kind"] == "gpu-power-cap"
    assert span.attributes["impairment.status"] == "fired"
    assert span.attributes["impairment.params.power_limit_w"] == 300
    assert span.attributes["impairment.deviation_ns"] == 2
    assert span.attributes["impairment.outside_window"] is False
    assert span.attributes["impairment.anchor.kind"] == "progress"
    assert span.attributes["impairment.anchor.levels.epoch"] == 3
    assert [(e.name, e.time_ns) for e in span.events] == [
        ("inject", 12),
        ("restore", 21),
        ("verify", 23),
    ]
    assert span.events[0].attributes == {"target.h1.ok": True}
    assert span.events[2].attributes == {"target.h1.ok": False}


def test_non_scalar_values_are_json_strings():
    (span,) = firing_spans([_fired()], {"cap": SPEC}, close_ns=CLOSE_NS)
    assert span.attributes["impairment.target.hosts"] == '["h1"]'
    for value in span.attributes.values():
        assert isinstance(value, (str, int, float, bool))


def test_not_fired_without_anchor_is_zero_length_at_close_time():
    """R13-EPOCH: never a span at 1970."""
    (span,) = firing_spans(
        [FiringRecord(name="cap", fired=False)], {"cap": SPEC}, close_ns=CLOSE_NS
    )
    assert span.start_ns == span.end_ns == CLOSE_NS
    assert span.attributes["impairment.status"] == "not_fired"
    assert span.events == ()


def test_not_fired_with_anchor_is_zero_length_at_the_anchor():
    rec = FiringRecord(
        name="cap", fired=False, anchor={"kind": "trial_start", "levels": {}, "observed_ns": 7}
    )
    (span,) = firing_spans([rec], {"cap": SPEC}, close_ns=CLOSE_NS)
    assert span.start_ns == span.end_ns == 7


def test_skipped_overlap_status():
    rec = FiringRecord(
        name="cap",
        fired=False,
        skipped_overlap=True,
        anchor={"kind": "trial_start", "levels": {"trial": 2}, "observed_ns": 7},
    )
    (span,) = firing_spans([rec], {"cap": SPEC}, close_ns=CLOSE_NS)
    assert span.attributes["impairment.status"] == "skipped_overlap"


def test_failed_manual_inject_starts_at_its_restore_with_an_inject_failed_event():
    """It touched the fabric and was restored: not the same as a trigger that never fired."""
    rec = FiringRecord(
        name="cap",
        fired=False,
        restore=_action(30, 31),
        verify=_action(32, 33),
        error="inject: boom",
    )
    (span,) = firing_spans([rec], {"cap": SPEC}, close_ns=CLOSE_NS)
    assert span.attributes["impairment.status"] == "inject_failed"
    assert (span.start_ns, span.end_ns) == (30, 33)
    assert span.attributes["impairment.error"] == "inject: boom"
    assert [(e.name, e.time_ns) for e in span.events] == [
        ("inject_failed", 30),
        ("restore", 31),
        ("verify", 33),
    ]
    assert span.events[0].attributes == {"error": "inject: boom"}


def test_failed_scheduled_inject_starts_when_due_not_at_its_anchor():
    rec = FiringRecord(
        name="cap",
        fired=False,
        anchor={"kind": "progress", "levels": {"epoch": 3}, "observed_ns": 5},
        scheduled_ns=40,
        restore=_action(41, 42),
        verify=_action(43, 44),
        error="inject: boom",
    )
    (span,) = firing_spans([rec], {"cap": SPEC}, close_ns=CLOSE_NS)
    assert span.attributes["impairment.status"] == "inject_failed"
    assert (span.start_ns, span.end_ns) == (40, 44)
    assert span.events[0].name == "inject_failed" and span.events[0].time_ns == 40


def test_failed_inject_whose_restore_also_failed_is_still_inject_failed():
    rec = FiringRecord(
        name="cap",
        fired=False,
        scheduled_ns=40,
        error="inject: boom; restore: unreachable",
    )
    (span,) = firing_spans([rec], {"cap": SPEC}, close_ns=CLOSE_NS)
    assert span.attributes["impairment.status"] == "inject_failed"
    assert span.start_ns == span.end_ns == 40
    assert [e.name for e in span.events] == ["inject_failed"]


def test_interrupted_inject_restored_at_close_is_inject_failed():
    rec = FiringRecord(
        name="cap",
        fired=False,
        restore=_action(50, 51),
        verify=_action(52, 53),
        error="inject interrupted: KeyboardInterrupt",
    )
    (span,) = firing_spans([rec], {"cap": SPEC}, close_ns=CLOSE_NS)
    assert span.attributes["impairment.status"] == "inject_failed"


@pytest.mark.parametrize("error", ["prepare: unreadable", "ledger: disk full"])
def test_prepare_or_ledger_failure_touched_nothing_and_is_not_fired(error):
    rec = FiringRecord(
        name="cap",
        fired=False,
        anchor={"kind": "trial_start", "levels": {}, "observed_ns": 7},
        scheduled_ns=9,
        error=error,
    )
    (span,) = firing_spans([rec], {"cap": SPEC}, close_ns=CLOSE_NS)
    assert span.attributes["impairment.status"] == "not_fired"
    assert span.attributes["impairment.error"] == error
    assert span.start_ns == span.end_ns == 7
    assert span.events == ()


def test_restore_failure_ends_at_inject_and_carries_error_and_note():
    rec = _fired(restore=None, verify=None, error="restore: unreachable", note="released early")
    (span,) = firing_spans([rec], {"cap": SPEC}, close_ns=CLOSE_NS)
    assert (span.start_ns, span.end_ns) == (11, 12)
    assert span.attributes["impairment.error"] == "restore: unreachable"
    assert span.attributes["impairment.note"] == "released early"


def test_optional_attributes_absent_when_unset():
    (span,) = firing_spans(
        [FiringRecord(name="cap", fired=False)], {"cap": SPEC}, close_ns=CLOSE_NS
    )
    for key in ("impairment.deviation_ns", "impairment.error", "impairment.note"):
        assert key not in span.attributes
    assert not any(k.startswith("impairment.anchor") for k in span.attributes)


def test_one_span_per_record_in_order():
    other = ImpairmentSpec(name="flap", kind="clab-link", target={"link": "a-b"})
    recs = [_fired(), FiringRecord(name="flap", fired=False), _fired()]
    spans = firing_spans(recs, {"cap": SPEC, "flap": other}, close_ns=CLOSE_NS)
    assert [s.name for s in spans] == ["impairment.cap", "impairment.flap", "impairment.cap"]


# --- the manager's error contract, end to end (a real ImpairmentManager) ---


class _FailingPrepare(FakeImpairment):
    def prepare(self) -> None:
        raise RuntimeError("prior state unreadable")


def _manager_record(tmp_path, adapter, *, stale_ledger_entry=False):
    from fabricgym._application.impairments.ledger import Ledger, LedgerEntry, Owner
    from fabricgym._application.impairments.manager import ImpairmentError, ImpairmentManager
    from tests.impairment_fakes import FakeClock, fake_definition

    spec = ImpairmentSpec(name="a", kind="fake", target={"id": "a"})
    ledger = Ledger(tmp_path / "fabric", "f")
    if stale_ledger_entry:  # same name already in the ledger: the write is refused
        ledger.add(
            LedgerEntry("a", "tests.fake", {"target": {"id": "a"}}, 1, Owner("h", 1, "x", "r0"))
        )
    m = ImpairmentManager(
        [spec], {"a": fake_definition()}, {"a": adapter}, ledger, Owner.current("r"), FakeClock()
    )
    with pytest.raises(ImpairmentError):
        m.fire("a")
    (rec,) = m.records()
    return rec


@pytest.mark.parametrize(
    ("case", "status"),
    [("inject", "inject_failed"), ("prepare", "not_fired"), ("ledger", "not_fired")],
)
def test_real_manager_failures_map_to_span_status(tmp_path, case, status):
    """If a manager error is reworded, the span status this depends on is caught here."""
    if case == "inject":
        rec = _manager_record(tmp_path, FakeImpairment({"id": "a"}, fail_inject=True))
    elif case == "prepare":
        rec = _manager_record(tmp_path, _FailingPrepare({"id": "a"}))
    else:
        rec = _manager_record(tmp_path, FakeImpairment({"id": "a"}), stale_ledger_entry=True)
    assert rec.inject_attempted() is (status == "inject_failed")
    (span,) = firing_spans(
        [rec], {"a": ImpairmentSpec(name="a", kind="fake", target={"id": "a"})}, close_ns=CLOSE_NS
    )
    assert span.attributes["impairment.status"] == status
    assert ("inject_failed" in [e.name for e in span.events]) is (status == "inject_failed")


def test_cycle_index_and_cut_short_are_span_attributes():
    (cycled, plain) = firing_spans(
        [_fired(cycle={"index": 2, "period_s": 10.0}, cut_short=True), _fired()],
        {"cap": SPEC},
        close_ns=CLOSE_NS,
    )
    assert cycled.attributes["impairment.cycle.index"] == 2
    assert cycled.attributes["impairment.cut_short"] is True
    assert "impairment.cycle.index" not in plain.attributes
    assert "impairment.cut_short" not in plain.attributes
