"""The telemetry source registry and per-node resolution against a platform's kind mappings."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import pytest

from fabricgym._domain.fabric.platform import KindMapping, PlatformMapping
from fabricgym._domain.telemetry_sources import (
    TELEMETRY_SOURCES,
    TelemetryDeclarationError,
    resolve_node_telemetry,
)


@dataclass
class N:
    name: str
    kind: str


def _platform(deployer: str, kind: str, telemetry: list[str] | Literal["none"]) -> PlatformMapping:
    return PlatformMapping.model_validate(
        {
            "name": deployer,
            "deployer": deployer,
            "addressing": {"source": "none"},
            "role_defaults": {
                "spine": {"nos": "linux"},
                "leaf": {"nos": "linux"},
                "host": {"nos": "linux"},
            },
            "kind_mappings": {kind: {"config_method": "exec", "telemetry": telemetry}},
        }
    )


def test_registry_declares_the_three_sources():
    assert set(TELEMETRY_SOURCES) == {"gnmi", "netdev", "otlp"}
    assert TELEMETRY_SOURCES["otlp"].scope == "workload"
    assert TELEMETRY_SOURCES["otlp"].deployers is None
    assert TELEMETRY_SOURCES["netdev"].deployers == frozenset({"containerlab"})
    assert TELEMETRY_SOURCES["gnmi"].deployers == frozenset({"containerlab", "physical"})
    assert TELEMETRY_SOURCES["gnmi"].requires_kind_profile


def test_node_without_mapping_names_node_kind_platform():
    with pytest.raises(
        TelemetryDeclarationError, match=r"node 'c1' \(kind 'mystery'\).*platform 'physical'"
    ):
        resolve_node_telemetry(
            [N("c1", "mystery")], _platform("physical", "x", "none"), lambda k: False
        )


def test_unknown_source_names_known_ones():
    with pytest.raises(TelemetryDeclarationError, match="gnmi, netdev, otlp"):
        resolve_node_telemetry(
            [N("s1", "x")], _platform("containerlab", "x", ["snmp"]), lambda k: True
        )


def test_source_unavailable_on_deployer():
    with pytest.raises(TelemetryDeclarationError, match="netdev.*physical"):
        resolve_node_telemetry(
            [N("s1", "x")], _platform("physical", "x", ["netdev"]), lambda k: True
        )


def test_gnmi_needs_a_kind_profile():
    """The refusal is the generic rule's, worded from the definition: it
    names the source, never a protocol of its own."""
    with pytest.raises(TelemetryDeclarationError) as exc_info:
        resolve_node_telemetry(
            [N("s1", "x")], _platform("containerlab", "x", ["gnmi"]), lambda k: False
        )
    message = str(exc_info.value)
    assert "kind 'x' has no telemetry profile for source 'gnmi'" in message
    assert "gNMI" not in message


def test_workload_scope_source_refused_on_a_kind():
    with pytest.raises(TelemetryDeclarationError, match="otlp.*workload"):
        resolve_node_telemetry(
            [N("s1", "x")], _platform("containerlab", "x", ["otlp"]), lambda k: True
        )


def test_resolves_declared_sources_and_none():
    plat = _platform("containerlab", "x", ["netdev", "gnmi"])
    assert resolve_node_telemetry([N("a", "x"), N("b", "x")], plat, lambda k: True) == {
        "a": ["netdev", "gnmi"],
        "b": ["netdev", "gnmi"],
    }
    assert resolve_node_telemetry(
        [N("a", "x")], _platform("physical", "x", "none"), lambda k: False
    ) == {"a": []}
    assert isinstance(plat.kind_mappings["x"], KindMapping)
