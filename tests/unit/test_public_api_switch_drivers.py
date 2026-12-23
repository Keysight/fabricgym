"""The desired-state and driver types an outside NOS plugin builds on."""

from __future__ import annotations

import inspect
import types
import typing

import pytest

import fabricgym._api_meta as api_meta
import fabricgym.fabric as fabric

FORBIDDEN = ("config_db", "sonic-cfggen", "PortChannel", "COUNTERS_DB")

NEW_EXPERIMENTAL = [
    "NodeDesiredState",
    "DesiredInterface",
    "DesiredVlanMember",
    "DesiredBundle",
    "DesiredSvi",
    "DesiredQos",
    "DesiredCounterPoll",
    "LiveNodeState",
    "LiveRouterInterface",
    "LiveBundle",
    "MergeOp",
    "MergeTable",
    "StateDiff",
    "StateConflict",
    "MergeCommandPlan",
    "PeerInfo",
    "BgpIdentity",
    "BgpdUnreachable",
    "AttestationResult",
    "attest_full",
    "port_number",
    "sort_ports",
    "resolve_bundles",
    "parse_lldpctl_json",
    "NOSAdapter",
    "ManagedSSHExecutor",
]


@pytest.mark.parametrize("name", NEW_EXPERIMENTAL)
def test_exported_and_marked_experimental(name):
    assert getattr(fabric, name) is not None
    assert api_meta.EXPORTS[f"fabricgym.fabric.{name}"] == "experimental"


def test_port_helpers():
    assert fabric.port_number("Ethernet40") == 40
    assert fabric.port_number("lo") == 0
    assert fabric.sort_ports(["Ethernet10", "Ethernet2"]) == ["Ethernet2", "Ethernet10"]


def _texts(obj: object) -> list[tuple[str, str]]:
    """Every docstring, and pydantic field description, reachable from obj."""
    out: list[tuple[str, str]] = []
    if isinstance(obj, types.FunctionType):
        out.append((obj.__qualname__, inspect.getdoc(obj) or ""))
    elif inspect.isclass(obj):
        out.append((obj.__qualname__, inspect.getdoc(obj) or ""))
        for attr, member in vars(obj).items():
            if attr.startswith("__") and attr != "__init__":
                continue
            if isinstance(member, (types.FunctionType, property)):
                out.append((f"{obj.__qualname__}.{attr}", inspect.getdoc(member) or ""))
        for fname, field in getattr(obj, "model_fields", {}).items():
            out.append((f"{obj.__qualname__}.{fname}", field.description or ""))
    return out


def test_no_sonic_terms_in_exported_docs():
    bad = []
    for name in NEW_EXPERIMENTAL:
        obj = getattr(fabric, name)
        texts = _texts(obj)
        if typing.get_origin(obj) is typing.Literal:
            texts = [(name, repr(obj))]
        for where, text in texts:
            bad.extend(f"{where}: {t}" for t in FORBIDDEN if t in text)
        bad.extend(f"{name} (name): {t}" for t in FORBIDDEN if t in name)
    assert not bad, bad


def test_exported_types_state_since():
    missing = [
        n
        for n in NEW_EXPERIMENTAL
        if n != "MergeTable"
        and (inspect.isclass(getattr(fabric, n)) or inspect.isfunction(getattr(fabric, n)))
        and "Since: v1.0.0" not in (inspect.getdoc(getattr(fabric, n)) or "")
    ]
    assert not missing, missing
