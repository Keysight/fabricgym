"""Discovered site facts (cable plant + host VRF), written by `fabric discover`.

First-class and user-visible at sites/<site>.discovered.yaml — commit it to
the lab repo. Tool-owned: re-discovery overwrites it. Replaces the retired
fabric/.cache mechanism (docs/site/contributing/design/fabric-model.md#build-offline)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from fabricgym._domain.fabric.layout import kind_named


class SiteDiscovered(BaseModel):
    """Discovered site facts (cable plant + host VRF), written by
    `fabric discover`. First-class and user-visible at
    sites/<site>.discovered.yaml — commit it to the lab repo. Tool-owned:
    re-discovery overwrites it. Replaces the retired fabric/.cache mechanism
    (see https://keysight.github.io/fabricgym/contributing/design/fabric-model.html#build-offline)."""

    file_kind: str = Field(
        default="site_discovered",
        description="Discriminator identifying this file's kind for lint/tooling.",
    )
    cables: list[dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "Cable plant discovered via LLDP, one entry per link (endpoints "
            "use FABRIC node names). Merged with any authored "
            "`inventory.cables`; a conflicting entry in both fails loudly "
            "showing both values."
        ),
    )
    vrf: dict[str, dict[str, str]] = Field(
        default_factory=dict,
        description=(
            "Discovered host VRF map: fabric node name -> {interface: VRF "
            "name}. Build stamps each entry onto that node's "
            "`vrf_per_interface`, so host traffic is bound to the per-NIC "
            "VRFs observed on the live host."
        ),
    )

    @classmethod
    def load_yaml(cls, path: Path) -> "SiteDiscovered":
        return cls.model_validate(yaml.safe_load(Path(path).read_text()))

    def save_yaml(self, path: Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(yaml.safe_dump(self.model_dump(mode="json"), sort_keys=False))


def discovered_path(site: str, write_dir: Path) -> Path:
    return write_dir / kind_named("site-discovered").path(site=site)
