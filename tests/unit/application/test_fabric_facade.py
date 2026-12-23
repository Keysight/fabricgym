"""node_executors() / verify_drift() application facades."""

from unittest import mock

import pytest

from fabricgym._application.fabric_facade import node_executors, verify_drift

pytestmark = pytest.mark.unit


def _fakes():
    executor = mock.Mock(name="executor")
    adapter = mock.Mock(name="adapter")
    return {"node1": executor}, {"node1": adapter}


def test_node_executors_yields_and_closes():
    executors, adapters = _fakes()
    with mock.patch(
        "fabricgym._application.fabric_facade.build_node_executors",
        return_value=(executors, adapters),
    ) as build:
        with node_executors(mock.sentinel.bound, mock.sentinel.creds) as (ex, ad):
            assert ex is executors and ad is adapters
            executors["node1"].close.assert_not_called()
    build.assert_called_once_with(mock.sentinel.bound, mock.sentinel.creds)
    executors["node1"].close.assert_called_once()


def test_node_executors_closes_on_body_exception():
    executors, adapters = _fakes()
    with mock.patch(
        "fabricgym._application.fabric_facade.build_node_executors",
        return_value=(executors, adapters),
    ):
        with pytest.raises(RuntimeError):
            with node_executors(mock.sentinel.bound, mock.sentinel.creds):
                raise RuntimeError("boom")
    executors["node1"].close.assert_called_once()


def test_node_executors_closes_remaining_when_one_close_raises():
    executor1 = mock.Mock(name="executor1")
    executor2 = mock.Mock(name="executor2")
    executor1.close.side_effect = RuntimeError("ssh connection already gone")
    executors = {"node1": executor1, "node2": executor2}
    adapters = {"node1": mock.Mock(), "node2": mock.Mock()}
    with mock.patch(
        "fabricgym._application.fabric_facade.build_node_executors",
        return_value=(executors, adapters),
    ):
        with pytest.raises(ExceptionGroup) as exc_info:
            with node_executors(mock.sentinel.bound, mock.sentinel.creds):
                pass
    # node2's close() must still be attempted even though node1's raised.
    executor2.close.assert_called_once()
    assert len(exc_info.value.exceptions) == 1
    assert isinstance(exc_info.value.exceptions[0], RuntimeError)


def test_verify_drift_delegates():
    executors, adapters = _fakes()
    with mock.patch("fabricgym._application.fabric_facade.DriftChecker") as checker_cls:
        checker_cls.return_value.verify.return_value = {"node1": "node1"}
        observed = verify_drift(mock.sentinel.bound, executors, adapters)
    assert observed == {"node1": "node1"}
    checker_cls.return_value.verify.assert_called_once_with(
        mock.sentinel.bound, executors, adapters, None
    )


def test_public_exports():
    from fabricgym import fabric

    assert fabric.node_executors is node_executors
    assert fabric.verify_drift is verify_drift
    from fabricgym.fabric import DriftError, ManagedSSHExecutor, NOSAdapter  # noqa: F401
