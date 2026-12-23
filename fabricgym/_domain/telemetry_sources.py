"""Telemetry source metadata, and the resolution of each node's declared sources.

Pure metadata: which sources exist, which deployers can provide them, and
whether they cover nodes or the run's workload. Runtime collectors live in
`_infrastructure/telemetry`. A kind mapping's `telemetry` declaration is
checked against this registry at build; nothing here names a NOS.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol

from fabricgym._domain.fabric.platform import PlatformMapping


class TelemetryDeclarationError(ValueError):
    """A telemetry declaration the registry cannot honour."""


@dataclass(frozen=True)
class TelemetrySourceDefinition:
    """What a source is and where it can run."""

    name: str
    scope: Literal["node", "workload"]
    deployers: frozenset[str] | None  # None: any deployer
    requires_kind_profile: bool = False
    health_metric: str | None = None
    """The source's per-node target gauge: 1 while the target is up, 0 while down.

    Exported with the source's data series so reports can show gaps; it never
    counts as data.
    """


TELEMETRY_SOURCES: Mapping[str, TelemetrySourceDefinition] = {
    d.name: d
    for d in (
        TelemetrySourceDefinition(
            "gnmi",
            "node",
            frozenset({"containerlab", "physical"}),
            requires_kind_profile=True,
            health_metric="gnmic_target_state",
        ),
        TelemetrySourceDefinition(
            "netdev",
            "node",
            frozenset({"containerlab"}),
            health_metric="fabricgym_netdev_target_up",
        ),
        TelemetrySourceDefinition("otlp", "workload", None),
    )
}


def health_metrics(source_names: Iterable[str] | None = None) -> list[str]:
    """The target gauges of ``source_names`` (every source when None), sorted."""
    chosen = (
        TELEMETRY_SOURCES.values()
        if source_names is None
        else (TELEMETRY_SOURCES[n] for n in source_names if n in TELEMETRY_SOURCES)
    )
    return sorted({d.health_metric for d in chosen if d.health_metric})


class _NamedKind(Protocol):
    name: str
    kind: str


def resolve_node_telemetry(
    nodes: Iterable[_NamedKind],
    platform: PlatformMapping,
    has_kind_profile: Callable[[str], bool],
) -> dict[str, list[str]]:
    """Each node's declared sources, from its kind's mapping on `platform`.

    `[]` means the kind is declared `none`. Raises TelemetryDeclarationError
    for a node whose kind has no mapping, an unknown source, a workload-scope
    source, a source the platform's deployer cannot provide, or a source that
    needs a kind profile the kind lacks.
    """
    deployer = platform.deployer_name
    known = ", ".join(sorted(TELEMETRY_SOURCES))
    resolved: dict[str, list[str]] = {}
    for node in nodes:
        where = f"node '{node.name}' (kind '{node.kind}') on platform '{platform.name}'"
        mapping = platform.kind_mappings.get(node.kind)
        if mapping is None:
            raise TelemetryDeclarationError(
                f"{where} has no kind mapping, so its telemetry is not declared"
            )
        sources = mapping.telemetry_sources()
        for source in sources:
            definition = TELEMETRY_SOURCES.get(source)
            if definition is None:
                raise TelemetryDeclarationError(
                    f"{where} declares unknown telemetry source '{source}'; known sources: {known}"
                )
            if definition.scope != "node":
                raise TelemetryDeclarationError(
                    f"{where} declares telemetry source '{source}', which covers a "
                    f"workload, not a node"
                )
            if definition.deployers is not None and deployer not in definition.deployers:
                raise TelemetryDeclarationError(
                    f"{where} declares telemetry source '{source}', which is not available "
                    f"on deployer '{deployer}' (it works with: "
                    f"{', '.join(sorted(definition.deployers))})"
                )
            if definition.requires_kind_profile and not has_kind_profile(node.kind):
                raise TelemetryDeclarationError(
                    f"{where} declares telemetry source '{source}' but kind '{node.kind}' "
                    f"has no telemetry profile for source '{source}'"
                )
        resolved[node.name] = sources
    return resolved
