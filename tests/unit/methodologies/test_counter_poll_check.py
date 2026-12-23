"""The counter-polling check reads each node's intervals through its driver and refuses coarse ones."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from fabricgym.fabric import CounterPollIntervals, NotSupportedByDriver
from fabricgym.methodologies import Check, counter_poll_check

pytestmark = pytest.mark.unit

_PATCH = "fabricgym._application.fabric_facade.node_driver"


def _fake(per_node):
    @contextmanager
    def node_driver(topology, node, credentials):
        value = per_node[node]
        if isinstance(value, Exception) and not isinstance(value, NotSupportedByDriver):
            raise value
        driver = MagicMock()
        if isinstance(value, NotSupportedByDriver):
            driver.counter_poll_intervals.side_effect = value
        else:
            driver.counter_poll_intervals.return_value = CounterPollIntervals(*value)
        yield driver, MagicMock()

    return node_driver


def _run(per_node, *, port=500, mark=1000):
    check = counter_poll_check(
        nodes=lambda target: list(per_node), max_port_ms=port, max_watermark_ms=mark
    )
    target = SimpleNamespace(topology=object(), credential_store=object())
    with patch(_PATCH, _fake(per_node)):
        ref = check.capture(target, None)
        return check, check.verify(target, None, ref)


def test_a_check_is_returned():
    check = counter_poll_check(nodes=lambda target: [], max_port_ms=500, max_watermark_ms=1000)
    assert isinstance(check, Check)
    assert check.name == "counter-polling"


def test_a_disabled_port_interval_is_a_problem():
    _, problems = _run({"sw1": (None, 1000, 1000)})
    assert len(problems) == 1
    assert "port polling disabled" in problems[0].text


def test_verify_reads_the_switch_again():
    check = counter_poll_check(nodes=lambda target: ["sw1"], max_port_ms=500, max_watermark_ms=1000)
    target = SimpleNamespace(topology=object(), credential_store=object())
    with patch(_PATCH, _fake({"sw1": (500, 1000, 1000)})):
        ref = check.capture(target, None)
    with patch(_PATCH, _fake({"sw1": (5000, 1000, 1000)})):
        problems = check.verify(target, None, ref)
    texts = [p.text for p in problems]
    assert any("port 5000 ms" in x for x in texts)
    assert any("changed during the run" in x for x in texts)


def test_unchanged_intervals_are_not_reported_as_a_change():
    check = counter_poll_check(nodes=lambda target: ["sw1"], max_port_ms=500, max_watermark_ms=1000)
    target = SimpleNamespace(topology=object(), credential_store=object())
    with patch(_PATCH, _fake({"sw1": (500, 1000, 1000)})):
        assert check.verify(target, None, check.capture(target, None)) == []


def test_a_value_error_from_the_driver_read_propagates():
    check = counter_poll_check(nodes=lambda target: ["sw1"], max_port_ms=500, max_watermark_ms=1000)
    target = SimpleNamespace(topology=object(), credential_store=object())

    @contextmanager
    def bad(topology, node, credentials):
        driver = MagicMock()
        driver.counter_poll_intervals.side_effect = ValueError("unparsable")
        yield driver, MagicMock()

    with patch(_PATCH, bad), pytest.raises(ValueError, match="unparsable"):
        check.capture(target, None)


def test_intervals_within_limits_have_no_problem():
    assert _run({"sw1": (500, 1000, 1000)})[1] == []


def test_coarse_and_disabled_intervals_are_named_in_one_problem():
    _, problems = _run({"sw1": (1000, 60000, None)})
    assert len(problems) == 1
    text = problems[0].text
    assert text.startswith("sw1:")
    assert "port 1000 ms" in text
    assert "queue watermark 60000 ms" in text
    assert "priority-group watermark disabled" in text
    assert not problems[0].transient


def test_a_node_whose_driver_lacks_the_read_is_a_problem():
    _, problems = _run({"sw1": NotSupportedByDriver("counter_poll_intervals")})
    assert len(problems) == 1
    assert "counter_poll_intervals" in problems[0].text
    assert not problems[0].transient


def test_a_node_without_a_session_is_a_problem_with_the_error_text():
    _, problems = _run({"sw1": ValueError("Node 'sw1' is configured by exec")})
    assert len(problems) == 1
    assert "configured by exec" in problems[0].text
    assert not problems[0].transient


def test_one_problem_per_failing_node():
    _, problems = _run({"a": (500, 1000, 1000), "b": (2000, 1000, 1000), "c": (500, None, 1000)})
    assert [p.text.split(":")[0] for p in problems] == ["b", "c"]
