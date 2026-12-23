import pytest

from fabricgym import methodologies as ex
from fabricgym._methodologies.checks import CheckError, capture_all, verify_all


def _check(results, *, settle=ex.Settle()):
    it = iter(results)

    def verify(target, params, ref):
        r = next(it)
        if isinstance(r, Exception):
            raise r
        return r

    return ex.Check("hosts", capture=lambda t, p: {"ref": 1}, verify=verify, settle=settle)


def test_clean_check_passes():
    assert (
        verify_all(
            [_check([[]])], None, None, {"hosts": 1}, sleep=lambda s: None, echo=lambda s: None
        )
        == []
    )


def test_transient_problems_settle():
    waits = []
    c = _check([[ex.Problem("clock high", transient=True)], []], settle=ex.Settle(3, 10.0))
    assert verify_all([c], None, None, {}, sleep=waits.append, echo=lambda s: None) == []
    assert waits == [10.0]


def test_a_lasting_problem_is_reported_after_retries():
    waits = []
    p = ex.Problem("clock high", transient=True)
    c = _check([[p], [p], [p]], settle=ex.Settle(2, 1.0))
    assert verify_all([c], None, None, {}, sleep=waits.append, echo=lambda s: None) == [
        "hosts: clock high"
    ]
    assert waits == [1.0, 1.0]


def test_a_non_transient_problem_is_not_retried():
    waits = []
    c = _check(
        [[ex.Problem("cap 200 W"), ex.Problem("clock", transient=True)]], settle=ex.Settle(3, 1.0)
    )
    assert verify_all([c], None, None, {}, sleep=waits.append, echo=lambda s: None) == [
        "hosts: cap 200 W",
        "hosts: clock",
    ]
    assert waits == []


def test_a_raising_verify_is_a_problem_not_a_crash():
    c = _check([ex.TargetError("h1: unreachable")])
    assert verify_all([c], None, None, {}, sleep=lambda s: None, echo=lambda s: None) == [
        "hosts: check raised: h1: unreachable"
    ]


def test_capture():
    assert capture_all([_check([])], None, None) == {"hosts": {"ref": 1}}

    def boom(t, p):
        raise ex.TargetError("down")

    with pytest.raises(CheckError, match="hosts.*down"):
        capture_all([ex.Check("hosts", boom, lambda *a: [])], None, None)
