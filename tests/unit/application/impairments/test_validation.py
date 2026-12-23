import dataclasses
from typing import Any, cast

import pytest

from fabricgym._application.impairments.validation import (
    ImpairmentValidationError,
    validate_impairments,
)
from fabricgym._domain.impairments.registry import ImpairmentRegistry
from fabricgym._domain.impairments.spec import ImpairmentSpec
from tests.impairment_fakes import fake_definition

pytestmark = pytest.mark.unit

TOPO = cast(Any, object())  # the fake definition ignores the topology


def _reg(actuation: float = 0.001) -> ImpairmentRegistry:
    r = ImpairmentRegistry()
    r.register(fake_definition(actuation=actuation))
    return r


def _spec(name="a", target=None, trigger=None) -> ImpairmentSpec:
    return ImpairmentSpec(
        name=name,
        kind="fake",
        target=target if target is not None else {"id": name},
        trigger=trigger,
    )


def _check(specs, *, reg=None, fid=None, callback=True, topology=TOPO, workload_name=None):
    validate_impairments(
        specs,
        topology=topology,
        registry=reg or _reg(),
        event_fidelity=fid or {},
        callback_run=callback,
        workload_name=workload_name,
    )


def _errors(**kw) -> list[str]:
    with pytest.raises(ImpairmentValidationError) as exc:
        _check(**kw)
    return exc.value.errors


def test_valid_lifecycle_trigger():
    _check([_spec(trigger={"anchor": {"kind": "trial_start"}, "tolerance": 0.01})])


def test_unknown_kind():
    bad = ImpairmentSpec(name="a", kind="nope", target={})
    assert any("no impairment kind 'nope'" in e for e in _errors(specs=[bad]))


def test_bad_target():
    assert any("target needs 'id'" in e for e in _errors(specs=[_spec(target={"x": 1})]))


def test_manual_on_plugin_run():
    errs = _errors(specs=[_spec()], callback=False)
    assert any("manual" in e and "callback" in e for e in errs)


def test_unsupported_anchor():
    t = {"anchor": {"kind": "iteration"}, "tolerance": 1.0}
    assert any("does not report 'iteration'" in e for e in _errors(specs=[_spec(trigger=t)]))


def test_unsupported_anchor_names_workload():
    t = {"anchor": {"kind": "iteration"}, "tolerance": 1.0}
    errs = _errors(specs=[_spec(trigger=t)], workload_name="traffic")
    assert any("workload traffic does not report 'iteration'" in e for e in errs)


def test_fidelity_exceeds_tolerance_names_numbers():
    t = {"anchor": {"kind": "iteration"}, "offset": 0.02, "tolerance": 0.05}
    errs = _errors(specs=[_spec(trigger=t)], fid={"iteration": 1.0})
    assert any("1.0" in e and "0.001" in e and "0.05" in e for e in errs)


def test_fidelity_within_tolerance():
    t = {"anchor": {"kind": "iteration"}, "tolerance": 1.5}
    _check([_spec(trigger=t)], fid={"iteration": 1.0})


def test_two_impairments_on_one_target_rejected():
    errs = _errors(specs=[_spec("a", {"id": "t"}), _spec("b", {"id": "t"})])
    assert any("same target" in e for e in errs)


def test_all_errors_reported_together():
    errs = _errors(specs=[_spec(target={}), ImpairmentSpec(name="z", kind="nope", target={})])
    assert len(errs) >= 2
    assert any("'a'" in e for e in errs)
    assert any("'z'" in e for e in errs)


def test_no_topology_skips_only_adapter_target_check():
    # the adapter's target check is skipped ...
    _check([_spec(target={"x": 1})], topology=None)
    # ... but every topology-independent check still runs
    assert any(
        "no impairment kind" in e
        for e in _errors(specs=[ImpairmentSpec(name="a", kind="nope", target={})], topology=None)
    )
    assert any("manual" in e for e in _errors(specs=[_spec()], callback=False, topology=None))
    assert any(
        "same target" in e
        for e in _errors(specs=[_spec("a", {"id": "t"}), _spec("b", {"id": "t"})], topology=None)
    )
    t = {"anchor": {"kind": "iteration"}, "tolerance": 0.05}
    assert _errors(specs=[_spec(trigger=t)], fid={"iteration": 1.0}, topology=None)


def test_different_kinds_on_one_target_accepted():
    reg = _reg()
    reg.register(dataclasses.replace(fake_definition(), name="fake2"))
    a = _spec("a", {"id": "t"})
    b = ImpairmentSpec(name="b", kind="tests.fake2", target={"id": "t"})
    _check([a, b], reg=reg)


def test_lifecycle_anchor_needs_callback_run():
    t = {"anchor": {"kind": "trial_start"}, "tolerance": 0.01}
    errs = _errors(specs=[_spec(trigger=t)], callback=False)
    assert any("'trial_start'" in e and "callback" in e for e in errs)


def test_run_start_anchor_allowed_on_plugin_run():
    t = {"anchor": {"kind": "run_start"}, "tolerance": 0.01}
    _check([_spec(trigger=t)], callback=False)


def _periodic(hold: float, period: float) -> ImpairmentSpec:
    return _spec(
        name="c",
        trigger={
            "anchor": {"kind": "run_start"},
            "hold": hold,
            "period": period,
            "tolerance": 10.0,
        },
    )


def test_gap_shorter_than_actuation_is_rejected() -> None:
    with pytest.raises(ImpairmentValidationError) as exc:
        _check([_periodic(56.0, 60.0)], reg=_reg(actuation=5.0), callback=False)
    msg = str(exc.value)
    assert "gap between firings (4 s" in msg and "5 s actuation" in msg


def test_gap_equal_to_actuation_passes_even_with_a_long_verify_timeout() -> None:
    # The verify timeout is a worst-case allowance, not part of the minimum gap.
    _check([_periodic(55.0, 60.0)], reg=_reg(actuation=5.0), callback=False)


@pytest.mark.parametrize(
    ("hold", "period", "actuation"),
    [
        (0.3, 2.3, 2.0),  # gpu-power-cap's 2 s; 2.3 - 0.3 is 1.9999999999999998 in floats
        (0.55, 0.7, 0.15),  # clab-link's 0.15 s; 0.7 - 0.55 is 0.1499999999999999
    ],
)
def test_gap_equal_to_actuation_passes_despite_float_rounding(
    hold: float, period: float, actuation: float
) -> None:
    _check([_periodic(hold, period)], reg=_reg(actuation=actuation), callback=False)


def _periodic_on(anchor: dict) -> ImpairmentSpec:
    return _spec(
        name="c",
        trigger={"anchor": anchor, "hold": 2.0, "period": 10.0, "tolerance": 10.0},
    )


def test_periodic_progress_anchor_without_a_match_on_its_level_is_rejected() -> None:
    for anchor in ({"kind": "epoch"}, {"kind": "epoch", "match": {"iteration": 2}}):
        errors = _errors(specs=[_periodic_on(anchor)], fid={"epoch": 1.0, "iteration": 1.0})
        assert errors == [
            "impairment 'c': a periodic trigger on 'epoch' needs match: {epoch: N}; "
            "without it the anchor can match more than once a run and start more than one cycle"
        ]


def test_periodic_anchors_that_match_once_per_scope_pass() -> None:
    fid = {"epoch": 1.0}
    _check([_periodic_on({"kind": "epoch", "match": {"epoch": 1}})], fid=fid, callback=False)
    _check([_periodic_on({"kind": "trial_start"})], fid=fid, callback=True)
    _check([_periodic_on({"kind": "run_start"})], fid=fid, callback=False)


def test_a_plain_progress_anchor_without_a_match_still_fires_every_time() -> None:
    plain = _spec(trigger={"anchor": {"kind": "epoch"}, "hold": 2.0, "tolerance": 10.0})
    _check([plain], fid={"epoch": 1.0}, callback=False)
