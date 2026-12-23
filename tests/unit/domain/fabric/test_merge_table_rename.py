"""The bundle merge tables lost the PortChannel name; deployments recorded
before the rename must still load (spec section 6)."""

from __future__ import annotations

import pydantic
import pytest

from fabricgym._domain.fabric.desired import MergeOp

pytestmark = pytest.mark.unit


def test_old_bundle_table_names_load_as_new() -> None:
    for old, new in [
        ("portchannel", "bundle"),
        ("portchannel_member", "bundle_member"),
        ("portchannel_interface", "bundle_interface"),
    ]:
        op = MergeOp.model_validate(
            {
                "kind": "delete",
                "table": old,
                "key": "PortChannel1|Ethernet0",
                "before": "PortChannel1",
                "after": "absent",
            }
        )
        assert op.table == new


def test_dumped_op_uses_new_name() -> None:
    op = MergeOp(kind="create", table="bundle_member", key="b|p", after="present")
    assert op.model_dump()["table"] == "bundle_member"


def test_unknown_table_still_rejected() -> None:
    with pytest.raises(pydantic.ValidationError):
        MergeOp.model_validate({"kind": "create", "table": "nonsense", "key": "k", "after": "x"})


def test_non_string_table_is_a_validation_error_not_a_crash() -> None:
    with pytest.raises(pydantic.ValidationError):
        MergeOp.model_validate({"kind": "create", "table": ["x"], "key": "k", "after": "x"})


def test_stored_applied_ops_record_loads_the_way_destroy_loads_it() -> None:
    """A platform_stash `applied_ops` record written before the rename goes
    through destroy's own load path (`_plan_undo`) and tears the bundle down."""
    from unittest.mock import MagicMock

    from fabricgym._infrastructure.fabric.physical_deployer import (
        PhysicalPlatformDeployer,
        _NodeWork,
    )
    from fabricgym.sonic.driver import SONiCDriver

    stored = [
        {
            "kind": "create",
            "table": "portchannel",
            "key": "PortChannel5",
            "before": None,
            "after": '{"mtu": "9100"}',
        },
        {
            "kind": "create",
            "table": "portchannel_member",
            "key": "PortChannel5|Ethernet0",
            "before": None,
            "after": "present",
        },
    ]
    adapter = SONiCDriver()
    seen: list[list[MergeOp]] = []
    real = adapter.generate_teardown_commands

    def spy(ops: list[MergeOp], baseline: dict) -> object:
        seen.append(ops)
        return real(ops, baseline)

    adapter.generate_teardown_commands = spy  # type: ignore[method-assign,assignment]
    node = MagicMock()
    node.name = "leaf1"
    PhysicalPlatformDeployer._plan_undo(
        node, adapter, stored, {}, _NodeWork(node=node, credential=MagicMock()), "permissive"
    )
    assert [op.table for op in seen[0]] == ["bundle", "bundle_member"]
