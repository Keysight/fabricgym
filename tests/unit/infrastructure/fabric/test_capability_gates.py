"""The desired-state and bundle gates ask the driver, not a list of kinds."""

from __future__ import annotations

import pytest

from fabricgym._infrastructure.fabric.addressing import AddressPlan
from fabricgym._infrastructure.fabric.bound_validation import BundleUnsupported, validate_bundles
from fabricgym._infrastructure.fabric.desired_state import build_desired_states
from fabricgym._infrastructure.fabric.physical_deployer import _unsupported_kind_nodes
from tests.unit.infrastructure.fabric.conftest import _with_kind
from tests.unit.infrastructure.fabric.test_bound_validation import _bundle_bound
from tests.unit.infrastructure.fabric.test_desired_state import _bound

pytestmark = pytest.mark.unit


def test_desired_state_built_for_a_kind_whose_driver_declares_it(acme_registry):
    bound = _with_kind(_bound(), "host1", "acme")
    assert set(build_desired_states(bound, AddressPlan())) == {"leaf1", "host1"}


def test_unknown_kind_is_skipped_not_raised():
    bound = _with_kind(_bound(), "host1", "nosuchkind")
    assert set(build_desired_states(bound, AddressPlan())) == {"leaf1"}
    assert _unsupported_kind_nodes(bound) == ["host1 (nosuchkind)"]


def test_deploy_kind_check_accepts_a_declared_kind(acme_registry):
    bound = _with_kind(_bound(), "host1", "acme")
    assert _unsupported_kind_nodes(bound) == []


def test_bundle_refused_when_a_driver_lacks_bundles(acme_registry):
    bound = _with_kind(_bundle_bound(), "leaf1", "acme")
    with pytest.raises(BundleUnsupported) as exc:
        validate_bundles(bound, deployer="physical")
    msg = str(exc.value)
    assert "leaf1 is 'acme'" in msg and "spine1 is 'sonic'" in msg
    assert "whose driver supports them" in msg


def test_sonic_vm_stays_excluded_from_desired_state_and_bundles():
    bound = _with_kind(_bound(), "host1", "sonic-vm")
    assert set(build_desired_states(bound, AddressPlan())) == {"leaf1"}
    assert _unsupported_kind_nodes(bound) == ["host1 (sonic-vm)"]
    with pytest.raises(BundleUnsupported, match="leaf1 is 'sonic-vm'"):
        validate_bundles(_with_kind(_bundle_bound(), "leaf1", "sonic-vm"), deployer="physical")
