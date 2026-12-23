"""Drivers apply merge plans and full replacements; core only hands them over.

Deploy's merge step and destroy's teardown call `adapter.apply_plan`, the
strict reload paths call `adapter.apply_replace`, and destroy's dry run shows
`adapter.plan_batches`. The SONiC bodies are today's, moved: the batches
pinned here are the ones core used to build itself.
"""

from __future__ import annotations

import base64
import io
import json
import tokenize
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pytest

from fabricgym._infrastructure.fabric import physical_deployer
from fabricgym._infrastructure.fabric.nos.ixos import IxOSAdapter
from fabricgym._infrastructure.fabric.nos.linux import LinuxAdapter
from fabricgym._infrastructure.fabric.nos_adapter import MergeCommandPlan, NotSupportedByDriver
from fabricgym._infrastructure.fabric.physical_deployer import PhysicalPlatformDeployer
from fabricgym.sonic.driver import SONiCDriver
from tests.unit.infrastructure.fabric.helpers import (
    make_bound_l2,
    make_credential_store,
    physical_platform,
)
from tests.unit.infrastructure.fabric.test_destroy_plan import _BASELINE, _TEARDOWN
from tests.unit.infrastructure.fabric.test_destroy_plan import (
    _teardown_adapter as _destroy_adapter,
)
from tests.unit.infrastructure.fabric.test_physical_deploy_modes import (
    _SONIC_DRIFTED,
    _SONIC_TARGET,
    _make_bound,
    _make_credential_store,
    _make_platform,
)
from tests.unit.infrastructure.fabric.test_physical_deploy_modes import (
    _fake_adapter as _deploy_adapter,
)

pytestmark = pytest.mark.unit

_PD = "fabricgym._infrastructure.fabric.physical_deployer"
_MSE = "fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor"

_NATIVE = {"BUFFER_QUEUE": {"Ethernet0|0-2": {"profile": "egress_lossy_profile"}}}


def _b64(doc: dict) -> str:
    return base64.b64encode(json.dumps(doc).encode("utf-8")).decode("ascii")


# --------------------------------------------------------------------------
# The shared type
# --------------------------------------------------------------------------


def test_merge_command_plan_carries_a_native_payload_not_an_overlay() -> None:
    plan = MergeCommandPlan(commands=["x"], native=_NATIVE)
    assert plan.native == _NATIVE
    assert "overlay" not in MergeCommandPlan.model_fields
    assert MergeCommandPlan().native is None


# --------------------------------------------------------------------------
# SONiC: today's batches, unchanged
# --------------------------------------------------------------------------


def test_sonic_plan_batches_are_commands_then_native_then_save() -> None:
    plan = MergeCommandPlan(
        pre_commands=["config vlan member del 3 Ethernet0"],
        commands=["config vlan del 3"],
        native=_NATIVE,
        save=True,
    )
    assert SONiCDriver().plan_batches(plan) == [
        ["sudo config vlan member del 3 Ethernet0", "sudo config vlan del 3"],
        [
            f"sudo sh -c 'echo {_b64(_NATIVE)} | base64 -d > /tmp/fabricgym_overlay.json'",
            "sudo sonic-cfggen -j /tmp/fabricgym_overlay.json --write-to-db",
        ],
        ["sudo config save -y"],
    ]


def test_sonic_plan_batches_omit_empty_parts() -> None:
    assert SONiCDriver().plan_batches(MergeCommandPlan(save=False)) == []
    assert SONiCDriver().plan_batches(MergeCommandPlan(native={}, save=True)) == [
        ["sudo config save -y"]
    ]


def test_sonic_apply_plan_pushes_exactly_its_batches_in_order() -> None:
    adapter = SONiCDriver()
    plan = MergeCommandPlan(commands=["config vlan add 3"], native=_NATIVE, save=True)
    session = MagicMock()
    adapter.apply_plan(session, plan)
    assert session.execute_batch.call_args_list == [
        call(batch) for batch in adapter.plan_batches(plan)
    ]


def test_sonic_apply_replace_pushes_the_document_and_reloads() -> None:
    doc = {"PORT": {"Ethernet0": {"mtu": "9100"}}}
    session = MagicMock()
    SONiCDriver().apply_replace(session, doc)
    session.execute_batch.assert_called_once_with(
        [
            f"sudo sh -c 'echo {_b64(doc)} | base64 -d > /tmp/fabricgym_config_db.json'",
            "sudo cp /tmp/fabricgym_config_db.json /etc/sonic/config_db.json",
            "sudo config reload -y",
        ]
    )


# --------------------------------------------------------------------------
# Linux and IxOS
# --------------------------------------------------------------------------


def test_linux_plan_batches_are_pre_and_commands_with_no_save() -> None:
    plan = MergeCommandPlan(pre_commands=["ip link set eth1 down"], commands=["ip a"], save=True)
    assert LinuxAdapter().plan_batches(plan) == [["ip link set eth1 down", "ip a"]]


def test_linux_apply_plan_pushes_its_batches() -> None:
    plan = MergeCommandPlan(commands=["ip link set eth1 mtu 9000"], save=False)
    session = MagicMock()
    LinuxAdapter().apply_plan(session, plan)
    session.execute_batch.assert_called_once_with(["ip link set eth1 mtu 9000"])


@pytest.mark.parametrize("adapter", [LinuxAdapter, IxOSAdapter])
def test_drivers_without_replace_refuse_it(adapter) -> None:
    with pytest.raises(NotSupportedByDriver) as exc:
        adapter().apply_replace(MagicMock(), {})
    assert exc.value.method == "apply_replace"


def test_ixos_has_no_plans_to_apply() -> None:
    """IxOS cannot produce a plan (`plan_merge_commands` refuses), so it
    refuses to show or apply one the same way."""
    with pytest.raises(NotImplementedError, match="read-only"):
        IxOSAdapter().plan_batches(MergeCommandPlan())
    with pytest.raises(NotImplementedError, match="read-only"):
        IxOSAdapter().apply_plan(MagicMock(), MergeCommandPlan())


# --------------------------------------------------------------------------
# Core hands plans to the driver
# --------------------------------------------------------------------------


@patch(f"{_PD}.DriftChecker")
@patch(f"{_PD}.get_adapter")
@patch(_MSE)
def test_deploy_merge_step_calls_apply_plan(mock_exec_cls, mock_get_adapter, mock_drift) -> None:
    mock_drift.return_value.verify.return_value = {}
    executor = MagicMock()
    mock_exec_cls.return_value = executor
    adapter = _deploy_adapter(live_mtu_sequence=[1500, 9000])
    mcp = MergeCommandPlan(commands=["sudo config interface mtu eth1 9000"])
    adapter.plan_merge_commands.return_value = mcp
    mock_get_adapter.return_value = adapter

    PhysicalPlatformDeployer(
        mapping=_make_platform(), credential_store=_make_credential_store()
    ).deploy(_make_bound(), force=False)

    adapter.apply_plan.assert_called_once_with(executor, mcp)


@patch(f"{_PD}.await_node_ready", return_value=1.0)
@patch(f"{_PD}.DriftChecker")
@patch(f"{_PD}.get_adapter")
@patch(_MSE)
def test_strict_fallback_calls_apply_replace_with_the_target(
    mock_exec_cls, mock_get_adapter, mock_drift, _ready
) -> None:
    mock_drift.return_value.verify.return_value = {}
    executor = MagicMock()
    mock_exec_cls.return_value = executor
    adapter = _deploy_adapter(
        live_mtu_sequence=[9000], snapshot_sequence=[_SONIC_DRIFTED, _SONIC_TARGET]
    )
    adapter.render_replace_config.return_value = _SONIC_TARGET
    mock_get_adapter.return_value = adapter

    PhysicalPlatformDeployer(
        mapping=_make_platform(), credential_store=_make_credential_store()
    ).deploy(_make_bound(convergence="strict", kind="sonic"), force=False)

    adapter.apply_replace.assert_called_once_with(executor, _SONIC_TARGET)


@patch(f"{_PD}.await_node_ready", return_value=1.0)
@patch(f"{_PD}.DriftChecker")
@patch(f"{_PD}.get_adapter")
@patch(_MSE)
def test_destroy_shows_plan_batches_and_applies_the_plan(
    mock_exec_cls, mock_get_adapter, mock_drift, _ready
) -> None:
    """The dry run's commands are the driver's `plan_batches`; executing the
    step hands the same plan to `apply_plan`, and the strict mismatch heal
    hands the baseline to `apply_replace`."""
    mock_drift.return_value.verify.return_value = {}
    executor = MagicMock()
    mock_exec_cls.return_value = executor
    # deploy-time capture, post-apply attestation, post-teardown (mismatch)
    from tests.unit.infrastructure.fabric.helpers import POST_APPLY_L2

    adapter = _destroy_adapter([_BASELINE, POST_APPLY_L2, POST_APPLY_L2])
    mock_get_adapter.return_value = adapter
    store = make_credential_store()
    deployer = PhysicalPlatformDeployer(mapping=physical_platform(), credential_store=store)
    deployed = deployer.deploy(make_bound_l2(convergence="strict", kind="sonic"))  # type: ignore[arg-type]

    adapter.plan_batches.side_effect = None
    adapter.plan_batches.return_value = [["undo-a"], ["undo-b", "save"]]
    adapter.apply_plan.reset_mock()
    adapter.apply_replace.reset_mock()
    planned = deployer.plan_destroy(deployed, store)
    undo = next(s for s in planned if s.action == "undo-ops")
    assert undo.commands == ("undo-a", "undo-b", "save")
    adapter.plan_batches.assert_called_once_with(_TEARDOWN)

    deployer.destroy(deployed)
    adapter.apply_plan.assert_called_once_with(executor, _TEARDOWN)
    adapter.apply_replace.assert_called_once_with(executor, _BASELINE)


# --------------------------------------------------------------------------
# Core carries no SONiC apply mechanics
# --------------------------------------------------------------------------


def _code_strings(path: Path) -> list[str]:
    """Every string literal in `path` that is code, not a docstring.

    A docstring is a string statement standing alone on its line(s); comments
    are not string tokens at all.
    """
    tokens = list(tokenize.generate_tokens(io.StringIO(path.read_text()).readline))
    out: list[str] = []
    significant = {tokenize.NEWLINE, tokenize.NL, tokenize.INDENT, tokenize.DEDENT}
    for i, tok in enumerate(tokens):
        if tok.type != tokenize.STRING:
            continue
        prev = next((t for t in reversed(tokens[:i]) if t.type != tokenize.COMMENT), None)
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        standalone = (prev is None or prev.type in significant) and (
            nxt is None or nxt.type in {tokenize.NEWLINE, tokenize.ENDMARKER}
        )
        if not standalone:
            out.append(tok.string)
    return out


@pytest.mark.parametrize("needle", ["sonic-cfggen", "config reload -y", "config_db.json"])
def test_physical_deployer_code_carries_no_sonic_apply_commands(needle: str) -> None:
    """The SONiC push commands left core. Scans code string literals, which is
    where a command would live; the strict-fallback halt message ("even after
    config reload of the intended target") names the event, not a command,
    and a test pins its wording."""
    source = Path(physical_deployer.__file__)
    assert not [s for s in _code_strings(source) if needle in s]


def test_physical_deployer_source_names_no_sonic_cfggen_anywhere() -> None:
    """Comments and docstrings included: nothing core does goes through it now."""
    assert "sonic-cfggen" not in Path(physical_deployer.__file__).read_text()


def test_code_string_scan_sees_code_literals(tmp_path: Path) -> None:
    """Guards the scanner above: it reports a command literal in code and
    skips docstrings and comments."""
    sample = tmp_path / "sample.py"
    sample.write_text(
        '"""doc with sonic-cfggen"""\n'
        "# comment with sonic-cfggen\n"
        'X = ["sudo sonic-cfggen -j f"]\n'
        "def f():\n"
        '    """doc, sonic-cfggen"""\n'
        '    raise ValueError("after config reload -y")\n'
    )
    assert _code_strings(sample) == ['"sudo sonic-cfggen -j f"', '"after config reload -y"']
