"""The card recipe of a lab type: what it creates, what a user fills in, what to test first.

Built from the same rules ``lab status`` enforces (``needs``, ``first_test``),
so a card and a status never disagree.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from fabricgym._application.lab_status.first_test import fits, missing_options
from fabricgym._application.lab_status.needs import (
    CHASSIS_PHRASE,
    RULE_PHRASES,
    UNPHRASED,
    PlatformNeeds,
    deployer_of,
    needs_for,
)
from fabricgym._application.offered_shapes import offered_shapes
from fabricgym._domain.fabric.shapes import LINUX_HOST, NIC_HOST, Shape
from fabricgym._domain.workloads.registry import WorkloadDefinition


@dataclass(frozen=True)
class FirstTestCard:
    """A workload that fits a lab type, and what must be set before it runs."""

    workload: str
    needs: tuple[str, ...]


@dataclass(frozen=True)
class TypeRecipe:
    """What a lab type's card shows."""

    creates: tuple[str, ...]
    fill_in: tuple[str, ...]
    first_tests: tuple[FirstTestCard, ...]


def _fill_in(shape: Shape, deployer: str) -> tuple[str, ...]:
    rules = needs_for(deployer)
    out = [
        RULE_PHRASES[name]
        for name in PlatformNeeds.__dataclass_fields__
        if name not in UNPHRASED and getattr(rules, name)
    ]
    if shape.endpoints not in (LINUX_HOST, NIC_HOST):
        out.append(CHASSIS_PHRASE)
    return tuple(out)


def _card(defn: WorkloadDefinition) -> FirstTestCard:
    needs: list[str] = []
    settings = defn.site_settings
    if settings is not None:
        for name, field in settings.model.model_fields.items():
            if field.is_required():
                needs.append(field.description or name)
    needs.extend(n.reason for n in missing_options(defn) if n.reason)
    return FirstTestCard(defn.qualified_name, tuple(needs))


def recipe(
    shape: Shape,
    deployer: str,
    workloads: Sequence[WorkloadDefinition],
    emulators: frozenset[str],
) -> TypeRecipe:
    """The card recipe of ``shape`` built on ``deployer``."""
    fitting = sorted(
        (d for d in workloads if fits(d, shape.endpoints, shape.platform, emulators)),
        key=lambda d: d.qualified_name,
    )
    return TypeRecipe(
        creates=("spec", "site") if needs_for(deployer).site_file else ("spec",),
        fill_in=_fill_in(shape, deployer),
        first_tests=tuple(_card(d) for d in fitting),
    )


__all__ = ["FirstTestCard", "TypeRecipe", "deployer_of", "offered_shapes", "recipe"]
