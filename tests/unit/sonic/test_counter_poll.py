"""Counter polling on SONiC: deploy writes FLEX_COUNTER_TABLE, cleanup restores it."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, cast
from unittest.mock import patch

import pytest

from fabricgym._domain.fabric.desired import (
    DesiredCounterPoll,
    DesiredInterface,
    MergeOp,
    NodeDesiredState,
)
from fabricgym._domain.fabric.spec import CounterPollConfig
from fabricgym._infrastructure.fabric.drift_checker import DriftChecker
from fabricgym._infrastructure.fabric.nos.ixos import IxOSAdapter
from fabricgym._infrastructure.fabric.nos.linux import LinuxAdapter
from fabricgym._infrastructure.fabric.state_diff import compute_state_diff, driver_overlays
from fabricgym.sonic import attest as sonic_attest
from fabricgym.sonic import counter_poll
from fabricgym.sonic import state as sonic_state
from fabricgym.sonic.driver import SONiCDriver
from tests.unit.infrastructure.fabric.test_desired_state import _bound

if TYPE_CHECKING:
    from fabricgym.fabric import ManagedSSHExecutor

pytestmark = pytest.mark.unit

PORT_KEY = "FLEX_COUNTER_TABLE|PORT"
ENABLED_100 = {"POLL_INTERVAL": "100", "FLEX_COUNTER_STATUS": "enable"}


def _desired(**groups: int) -> NodeDesiredState:
    return NodeDesiredState(
        node="leaf1",
        kind="sonic",
        interfaces=[DesiredInterface(name="Ethernet0")],
        counter_poll=DesiredCounterPoll(**groups),
    )


def _config_db(port_fields: dict[str, str] | None) -> dict:
    flex = {
        "QUEUE": {"POLL_INTERVAL": "10000", "FLEX_COUNTER_STATUS": "enable"},
        "QUEUE_WATERMARK": {"POLL_INTERVAL": "10000", "FLEX_COUNTER_STATUS": "enable"},
        "PG_WATERMARK": {"POLL_INTERVAL": "10000", "FLEX_COUNTER_STATUS": "enable"},
    }
    if port_fields is not None:
        flex["PORT"] = port_fields
    return {
        "PORT": {"Ethernet0": {"mtu": "9100", "admin_status": "up"}},
        "FLEX_COUNTER_TABLE": flex,
    }


def _diff(desired: NodeDesiredState, config_db: dict, *, force: bool = True):
    live = sonic_state.discover_desired_scope(config_db, desired)
    return compute_state_diff(
        desired, live, force=force, overlays=driver_overlays(SONiCDriver(), desired)
    )


def _cp_ops(diff) -> list[MergeOp]:
    return [op for op in diff.ops if op.table == "counter_poll"]


# --- the overlay ------------------------------------------------------------------


def test_overlay_only_set_groups() -> None:
    assert counter_poll.overlay_for(DesiredCounterPoll(port_ms=100)) == {PORT_KEY: ENABLED_100}


def test_overlay_names_every_set_group() -> None:
    overlay = counter_poll.overlay_for(
        DesiredCounterPoll(port_ms=100, queue_watermark_ms=1000, pg_watermark_ms=2000)
    )
    assert overlay == {
        PORT_KEY: ENABLED_100,
        "FLEX_COUNTER_TABLE|QUEUE_WATERMARK": {
            "POLL_INTERVAL": "1000",
            "FLEX_COUNTER_STATUS": "enable",
        },
        "FLEX_COUNTER_TABLE|PG_WATERMARK": {
            "POLL_INTERVAL": "2000",
            "FLEX_COUNTER_STATUS": "enable",
        },
    }


def test_driver_hands_the_overlay_to_core() -> None:
    desired = _desired(port_ms=100)
    assert SONiCDriver().counter_poll_overlay(desired) == {PORT_KEY: ENABLED_100}
    assert driver_overlays(SONiCDriver(), desired) == {"counter_poll": {PORT_KEY: ENABLED_100}}


def test_driver_has_no_overlay_without_counter_poll() -> None:
    assert SONiCDriver().counter_poll_overlay(NodeDesiredState(node="n", kind="sonic")) is None


@pytest.mark.parametrize("adapter", [LinuxAdapter, IxOSAdapter])
def test_drivers_without_counter_poll_return_none(adapter) -> None:
    assert adapter().counter_poll_overlay(_desired(port_ms=100)) is None


def test_capabilities_declare_the_ranges() -> None:
    assert SONiCDriver.capabilities.counter_poll_ranges_ms == counter_poll.RANGES_MS
    assert set(counter_poll.RANGES_MS) == {"port_ms", "queue_watermark_ms", "pg_watermark_ms"}


# --- live read and diff -------------------------------------------------------------


def test_live_read_projects_to_owned_fields() -> None:
    # A field deploy never writes (here a delay flag) must not make the
    # entry look changed forever.
    config_db = _config_db({**ENABLED_100, "FLEX_COUNTER_DELAY_STATUS": "false"})
    live = sonic_state.discover_desired_scope(config_db, _desired(port_ms=100))
    assert live.overlay_live("counter_poll") == {PORT_KEY: ENABLED_100}
    assert _cp_ops(_diff(_desired(port_ms=100), config_db)) == []


def test_diff_journals_prior_interval() -> None:
    before = {"POLL_INTERVAL": "1000", "FLEX_COUNTER_STATUS": "enable"}
    ops = _cp_ops(_diff(_desired(port_ms=100), _config_db(before)))
    assert len(ops) == 1
    op = ops[0]
    assert (op.kind, op.key) == ("modify", PORT_KEY)
    assert op.before is not None
    assert json.loads(op.before) == before
    assert json.loads(op.after) == ENABLED_100


def test_diff_creates_an_absent_group() -> None:
    ops = _cp_ops(_diff(_desired(port_ms=100), _config_db(None)))
    assert [(op.kind, op.key) for op in ops] == [("create", PORT_KEY)]


# --- apply -------------------------------------------------------------------------


def test_apply_plan_hsets_the_two_fields() -> None:
    before = {"POLL_INTERVAL": "1000", "FLEX_COUNTER_STATUS": "enable"}
    desired = _desired(port_ms=100)
    plan = sonic_state.plan_merge_commands(_diff(desired, _config_db(before)), desired)
    assert plan.commands == [
        f"sonic-db-cli CONFIG_DB HSET '{PORT_KEY}' FLEX_COUNTER_STATUS enable POLL_INTERVAL 100"
    ]
    assert not any("DEL" in c for c in plan.pre_commands + plan.commands)
    assert plan.native is None


# --- teardown ----------------------------------------------------------------------


def _teardown(op: MergeOp, baseline: dict) -> list[str]:
    plan = sonic_state.generate_teardown_commands([op], baseline)
    assert plan.native is None
    return plan.pre_commands + plan.commands


def test_teardown_rewrites_baseline_without_delete() -> None:
    before = {"POLL_INTERVAL": "1000", "FLEX_COUNTER_STATUS": "enable"}
    baseline = _config_db(before)
    (op,) = _cp_ops(_diff(_desired(port_ms=100), baseline))
    commands = _teardown(op, baseline)
    assert any(f"HSET '{PORT_KEY}'" in c and "POLL_INTERVAL 1000" in c for c in commands), commands
    assert not any(f"DEL '{PORT_KEY}'" in c for c in commands), commands


def test_teardown_deletes_when_baseline_absent() -> None:
    baseline = _config_db(None)
    (op,) = _cp_ops(_diff(_desired(port_ms=100), baseline))
    assert _teardown(op, baseline) == [f"sonic-db-cli CONFIG_DB DEL '{PORT_KEY}'"]


def test_teardown_removes_a_field_the_baseline_lacked() -> None:
    before = {"POLL_INTERVAL": "1000"}
    baseline = _config_db(before)
    (op,) = _cp_ops(_diff(_desired(port_ms=100), baseline))
    assert _teardown(op, baseline) == [
        f"sonic-db-cli CONFIG_DB HSET '{PORT_KEY}' POLL_INTERVAL 1000",
        f"sonic-db-cli CONFIG_DB HDEL '{PORT_KEY}' FLEX_COUNTER_STATUS",
    ]


def test_teardown_restores_a_disabled_group() -> None:
    before = {"POLL_INTERVAL": "1000", "FLEX_COUNTER_STATUS": "disable"}
    baseline = _config_db(before)
    (op,) = _cp_ops(_diff(_desired(port_ms=100), baseline))
    assert _teardown(op, baseline) == [
        f"sonic-db-cli CONFIG_DB HSET '{PORT_KEY}' FLEX_COUNTER_STATUS disable POLL_INTERVAL 1000"
    ]


# --- strict: render, owned keys, attestation ---------------------------------------


def test_strict_render_includes_counter_poll() -> None:
    baseline = _config_db({"POLL_INTERVAL": "1000", "FLEX_COUNTER_DELAY_STATUS": "false"})
    out = sonic_state.render_replace_config(baseline, _desired(port_ms=100))
    assert out["FLEX_COUNTER_TABLE"]["PORT"] == {
        "POLL_INTERVAL": "100",
        "FLEX_COUNTER_STATUS": "enable",
        "FLEX_COUNTER_DELAY_STATUS": "false",
    }
    # Every group deploy does not set is kept from the baseline.
    assert out["FLEX_COUNTER_TABLE"]["QUEUE"] == baseline["FLEX_COUNTER_TABLE"]["QUEUE"]
    assert (
        out["FLEX_COUNTER_TABLE"]["PG_WATERMARK"]
        == (baseline["FLEX_COUNTER_TABLE"]["PG_WATERMARK"])
    )
    assert baseline["FLEX_COUNTER_TABLE"]["PORT"]["POLL_INTERVAL"] == "1000"  # not mutated


def test_strict_render_creates_an_absent_group() -> None:
    out = sonic_state.render_replace_config(_config_db(None), _desired(port_ms=100))
    assert out["FLEX_COUNTER_TABLE"]["PORT"] == ENABLED_100


def test_owned_keys_include_counter_poll() -> None:
    owned = sonic_state.owned_configdb_keys(_desired(port_ms=100))
    assert {f"{PORT_KEY}|POLL_INTERVAL", f"{PORT_KEY}|FLEX_COUNTER_STATUS"} <= owned


def test_attestation_fails_on_an_owned_counter_poll_field() -> None:
    desired = _desired(port_ms=100)
    target = sonic_state.render_replace_config(_config_db(None), desired)
    live = _config_db({"POLL_INTERVAL": "500", "FLEX_COUNTER_STATUS": "enable"})
    live["FLEX_COUNTER_TABLE"]["PORT"]["FLEX_COUNTER_DELAY_STATUS"] = "true"
    result = sonic_attest.attest_owned(live, target, desired)
    assert result.diff_lines == [f"{PORT_KEY}|POLL_INTERVAL: intended='100' live='500'"]
    assert result.info_lines == [f"{PORT_KEY}|FLEX_COUNTER_DELAY_STATUS: intended=None live='true'"]


def test_watermark_untouched_when_unset() -> None:
    desired = _desired(port_ms=100)
    baseline = _config_db({"POLL_INTERVAL": "1000", "FLEX_COUNTER_STATUS": "enable"})
    baseline["FLEX_COUNTER_TABLE"]["QUEUE_WATERMARK"]["POLL_INTERVAL"] = "60000"
    diff = _diff(desired, baseline)
    plan = sonic_state.plan_merge_commands(diff, desired)
    teardown = sonic_state.generate_teardown_commands(diff.ops, baseline)
    names = [op.key for op in diff.ops]
    names += sorted(sonic_state.owned_configdb_keys(desired))
    names += plan.pre_commands + plan.commands
    names += teardown.pre_commands + teardown.commands
    for name in names:
        assert "QUEUE_WATERMARK" not in name and "PG_WATERMARK" not in name, name


# --- drift -------------------------------------------------------------------------


def test_drift_reports_changed_interval() -> None:
    bound = _bound()
    nodes = [
        n.model_copy(update={"counter_poll": CounterPollConfig(port_ms=100)})
        if n.name == "leaf1"
        else n
        for n in bound.nodes
    ]
    bound = bound.model_copy(update={"nodes": nodes})
    live_db = _config_db({"POLL_INTERVAL": "500", "FLEX_COUNTER_STATUS": "enable"})
    driver = SONiCDriver()
    with patch.object(SONiCDriver, "_fetch_cfggen_data", return_value=live_db):
        entries = DriftChecker().verify_desired(
            bound, {"leaf1": cast("ManagedSSHExecutor", object())}, {"leaf1": driver}
        )
    poll = [e for e in entries if "counter_poll" in e]
    assert len(poll) == 1, entries
    assert PORT_KEY in poll[0] and '"POLL_INTERVAL": "500"' in poll[0]
    assert '"POLL_INTERVAL": "100"' in poll[0]


# --- what was in effect before deploy ----------------------------------------------
#
# FlexCounterOrch applies only what a SET carries: an HDEL of POLL_INTERVAL
# or FLEX_COUNTER_STATUS, or a DEL of the entry, leaves the running group as
# it was (seen on SONiC 202511). So for a field CONFIG_DB lacked, deploy
# journals the value FLEX_COUNTER_DB had in effect, and cleanup writes it
# back before removing the field.


class _Switch:
    """Answers the cfggen dump and the FLEX_COUNTER_DB read; records commands."""

    def __init__(self, config_db: dict, in_effect: str) -> None:
        self.config_db = config_db
        self.in_effect = in_effect
        self.commands: list[str] = []

    def execute_single(self, command: str, timeout: int = 30):
        self.commands.append(command)

        class R:
            stderr = ""
            returncode = 0
            stdout = self.in_effect if "FLEX_COUNTER_DB" in command else json.dumps(self.config_db)

        return R()


def _journal(switch: _Switch, desired: NodeDesiredState) -> list[MergeOp]:
    live = SONiCDriver().discover_desired_scope(switch, desired)  # type: ignore[arg-type]
    diff = compute_state_diff(
        desired, live, force=True, overlays=driver_overlays(SONiCDriver(), desired)
    )
    return _cp_ops(diff)


def test_cleanup_puts_back_the_interval_in_effect_when_the_baseline_lacked_it() -> None:
    baseline = _config_db({"FLEX_COUNTER_STATUS": "enable"})
    switch = _Switch(baseline, "1\n1000\nenable\n")
    (op,) = _journal(switch, _desired(port_ms=100))
    assert op.kind == "modify"
    assert op.before is not None
    assert json.loads(op.before) == {
        "FLEX_COUNTER_STATUS": "enable",
        "POLL_INTERVAL@in_effect": "1000",
    }
    assert _teardown(op, baseline) == [
        # Runtime back to 1000 first; then CONFIG_DB back to the baseline.
        f"sonic-db-cli CONFIG_DB HSET '{PORT_KEY}' FLEX_COUNTER_STATUS enable POLL_INTERVAL 1000",
        f"sonic-db-cli CONFIG_DB HDEL '{PORT_KEY}' POLL_INTERVAL",
    ]


def test_cleanup_puts_back_what_was_in_effect_when_the_baseline_lacked_the_entry() -> None:
    baseline = _config_db(None)
    switch = _Switch(baseline, "1\n2000\ndisable\n")
    (op,) = _journal(switch, _desired(port_ms=100))
    assert op.before is not None
    assert json.loads(op.before) == {
        "FLEX_COUNTER_STATUS@in_effect": "disable",
        "POLL_INTERVAL@in_effect": "2000",
    }
    commands = _teardown(op, baseline)
    assert commands == [
        f"sonic-db-cli CONFIG_DB HSET '{PORT_KEY}' FLEX_COUNTER_STATUS disable POLL_INTERVAL 2000",
        # Removing both fields removes the entry: CONFIG_DB is the baseline again.
        f"sonic-db-cli CONFIG_DB HDEL '{PORT_KEY}' FLEX_COUNTER_STATUS POLL_INTERVAL",
    ]
    assert not any(f"DEL '{PORT_KEY}'" in c and "HDEL" not in c for c in commands)


# A lookup miss is never a guess: cleanup restores only running state it read.
# For a field with no observed value it removes the field (or the entry), as
# before deploy journaled anything, which leaves polling as deploy set it, and
# it warns naming the group. It never writes `disable` or a default interval.


def _no_disable_or_guess(commands: list[str]) -> None:
    for command in commands:
        assert "disable" not in command, command
        assert not ("HSET" in command and "FLEX_COUNTER_STATUS" in command), command


def test_a_group_flex_counter_db_lacks_journals_nothing_in_effect(caplog) -> None:
    baseline = _config_db(None)
    switch = _Switch(baseline, "0\n\n\n")
    (op,) = _journal(switch, _desired(port_ms=100))
    assert op.kind == "create"
    with caplog.at_level("WARNING"):
        commands = _teardown(op, baseline)
    assert commands == [f"sonic-db-cli CONFIG_DB DEL '{PORT_KEY}'"]
    _no_disable_or_guess(commands)
    assert "PORT_STAT_COUNTER" in caplog.text


def test_a_missing_group_under_an_entry_lacking_status_writes_no_status(caplog) -> None:
    baseline = _config_db({"POLL_INTERVAL": "1000"})
    switch = _Switch(baseline, "0\n\n\n")
    (op,) = _journal(switch, _desired(port_ms=100))
    assert op.before is not None
    assert json.loads(op.before) == {"POLL_INTERVAL": "1000"}
    with caplog.at_level("WARNING"):
        commands = _teardown(op, baseline)
    assert commands == [
        f"sonic-db-cli CONFIG_DB HSET '{PORT_KEY}' POLL_INTERVAL 1000",
        f"sonic-db-cli CONFIG_DB HDEL '{PORT_KEY}' FLEX_COUNTER_STATUS",
    ]
    _no_disable_or_guess(commands)
    assert "PORT_STAT_COUNTER" in caplog.text and "FLEX_COUNTER_STATUS" in caplog.text


def test_a_missing_group_under_an_entry_with_status_writes_no_guessed_interval(caplog) -> None:
    baseline = _config_db({"FLEX_COUNTER_STATUS": "enable"})
    switch = _Switch(baseline, "0\n\n\n")
    (op,) = _journal(switch, _desired(port_ms=100))
    assert op.before is not None
    assert json.loads(op.before) == {"FLEX_COUNTER_STATUS": "enable"}
    with caplog.at_level("WARNING"):
        commands = _teardown(op, baseline)
    assert commands == [
        f"sonic-db-cli CONFIG_DB HSET '{PORT_KEY}' FLEX_COUNTER_STATUS enable",
        f"sonic-db-cli CONFIG_DB HDEL '{PORT_KEY}' POLL_INTERVAL",
    ]
    assert "PORT_STAT_COUNTER" in caplog.text and "POLL_INTERVAL" in caplog.text


def test_a_running_group_lacking_a_field_journals_only_the_field_it_has(caplog) -> None:
    baseline = _config_db(None)
    switch = _Switch(baseline, "1\n\nenable\n")
    (op,) = _journal(switch, _desired(port_ms=100))
    assert op.before is not None
    assert json.loads(op.before) == {"FLEX_COUNTER_STATUS@in_effect": "enable"}
    with caplog.at_level("WARNING"):
        commands = _teardown(op, baseline)
    assert commands == [
        f"sonic-db-cli CONFIG_DB HSET '{PORT_KEY}' FLEX_COUNTER_STATUS enable",
        f"sonic-db-cli CONFIG_DB HDEL '{PORT_KEY}' FLEX_COUNTER_STATUS POLL_INTERVAL",
    ]
    assert "PORT_STAT_COUNTER" in caplog.text and "POLL_INTERVAL" in caplog.text


def test_cleanup_of_observed_values_does_not_warn(caplog) -> None:
    baseline = _config_db({"FLEX_COUNTER_STATUS": "enable"})
    (op,) = _journal(_Switch(baseline, "1\n1000\nenable\n"), _desired(port_ms=100))
    with caplog.at_level("WARNING"):
        _teardown(op, baseline)
    assert caplog.text == ""


def test_a_read_with_the_wrong_line_count_fails() -> None:
    with pytest.raises(ValueError, match="FLEX_COUNTER_DB read printed 2 lines for 1 groups"):
        counter_poll.parse_in_effect("1000\nenable\n", ["PORT"])


def test_the_read_asks_for_the_groups_lacking_a_field_only() -> None:
    config_db = _config_db(ENABLED_100)
    config_db["FLEX_COUNTER_TABLE"]["QUEUE_WATERMARK"] = {"FLEX_COUNTER_STATUS": "enable"}
    switch = _Switch(config_db, "1\n60000\nenable\n")
    ops = _journal(switch, _desired(port_ms=100, queue_watermark_ms=1000))
    (read,) = [c for c in switch.commands if "FLEX_COUNTER_DB" in c]
    assert read.startswith("sonic-db-cli FLEX_COUNTER_DB EVAL '")
    assert "FLEX_COUNTER_GROUP_TABLE:" in read
    assert read.endswith(" 0 QUEUE_WATERMARK_STAT_COUNTER")
    assert [op.key for op in ops] == ["FLEX_COUNTER_TABLE|QUEUE_WATERMARK"]


def test_no_flex_counter_read_when_config_db_holds_both_fields() -> None:
    switch = _Switch(_config_db({"POLL_INTERVAL": "1000", "FLEX_COUNTER_STATUS": "enable"}), "")
    _journal(switch, _desired(port_ms=100))
    assert not any("FLEX_COUNTER_DB" in c for c in switch.commands)


def test_a_failed_flex_counter_read_fails_the_live_read() -> None:
    class Failing(_Switch):
        def execute_single(self, command: str, timeout: int = 30):
            result = super().execute_single(command, timeout)
            if "FLEX_COUNTER_DB" in command:
                result.returncode, result.stderr = 1, "no such db"
            return result

    with pytest.raises(RuntimeError, match="no such db"):
        _journal(Failing(_config_db(None), ""), _desired(port_ms=100))
