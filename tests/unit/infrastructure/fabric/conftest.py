"""Shared fixtures for the NOS-driver tests: a fake `acme` NOS injected into
the registry, plus a capability-less `bare` one."""

from __future__ import annotations

import pytest

from fabricgym._infrastructure.fabric import nos_registry
from fabricgym._infrastructure.fabric.nos_registry import (
    DriverCapabilities,
    NosDefinition,
    NosRegistry,
)


class _AcmeDriver:
    capabilities = DriverCapabilities(desired_state=True, bundles=False)


class _BareDriver:
    capabilities = DriverCapabilities()


def _registry_with(defn: NosDefinition) -> NosRegistry:
    reg = NosRegistry()
    for existing in nos_registry.default_nos_registry().definitions():
        reg.register(existing, "fabricgym")
    reg.register(defn, "fabricgym")
    return reg


@pytest.fixture
def acme_registry(monkeypatch):
    reg = _registry_with(
        NosDefinition(vendor="fabricgym", name="acme", kind="acme", driver=_AcmeDriver)
    )
    monkeypatch.setattr(nos_registry, "default_nos_registry", lambda: reg)
    return reg


@pytest.fixture
def bare_registry(monkeypatch):
    reg = _registry_with(
        NosDefinition(vendor="fabricgym", name="bare", kind="bare", driver=_BareDriver)
    )
    monkeypatch.setattr(nos_registry, "default_nos_registry", lambda: reg)
    return reg


def _with_kind(bound, name, kind):
    nodes = [n.model_copy(update={"kind": kind}) if n.name == name else n for n in bound.nodes]
    return bound.model_copy(update={"nodes": nodes})
