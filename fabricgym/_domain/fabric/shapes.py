"""Lab types: the platform + endpoint combinations a lab can be built as.

A lab type (a ``Shape``) pairs a deployment platform with the kind of traffic endpoints
attached to it. ``scaffold`` is the extra argv for ``fabric init --site`` that
writes the matching site file; ``endpoint_kind`` reads a shape's endpoints
back from such a file. Each type also carries its card words (``title``,
``blurb``), a ``recommended`` and a ``featured`` mark, and a sort ``rank``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from fabricgym._domain.fabric.site import SiteSpec

LINUX_HOST = "linux-host"
NIC_HOST = "nic-host"


@dataclass(frozen=True)
class Shape:
    """One offered lab type.

    ``endpoints`` is ``"linux-host"``, ``"nic-host"`` or a chassis kind.
    ``scaffold`` is the extra argv for ``fabric init --site``. ``title`` and
    ``blurb`` are the card words; ``recommended`` marks the one start-here
    type, ``featured`` the types shown up front, and ``rank`` the order.
    """

    id: str
    platform: str
    endpoints: str
    words: str
    scaffold: tuple[str, ...]
    title: str
    blurb: str
    recommended: bool
    featured: bool
    rank: int


def _shape(
    platform: str, endpoints: str, words: str, *, title: str, blurb: str, rank: int
) -> Shape:
    return Shape(
        id=f"{platform}+{endpoints}",
        platform=platform,
        endpoints=endpoints,
        words=words,
        scaffold=("--where", platform, "--endpoints", endpoints),
        title=title,
        blurb=blurb,
        recommended=platform == "containerlab",
        featured=platform in ("containerlab", "physical"),
        rank=rank,
    )


def shapes(platforms: Iterable[str], chassis_kinds: Iterable[str]) -> list[Shape]:
    """Return the lab types offered for the installed platforms and chassis kinds.

    Platforms that are not installed are skipped, and containerlab is never
    offered with a chassis (an emulator chassis needs real cabling). The
    result is sorted by ``rank``.
    """
    installed = set(platforms)
    kinds = list(chassis_kinds)
    out: list[Shape] = []
    if "containerlab" in installed:
        out.append(
            _shape(
                "containerlab",
                LINUX_HOST,
                "Emulated switches and Linux hosts on this machine",
                title="Try it on this machine",
                blurb="Emulated switches and Linux hosts in containerlab; nothing to cable.",
                rank=0,
            )
        )
    for platform, base, label, switches in (
        ("physical", 10, "Real switches", "Routed switches"),
        ("physical-l2", 20, "Real switches (L2 only)", "L2-only switches"),
    ):
        if platform not in installed:
            continue
        out.append(
            _shape(
                platform,
                LINUX_HOST,
                f"Real switches ({platform}) with Linux hosts",
                title=f"{label} + Linux hosts",
                blurb=f"{switches} you reach over the network, with Linux hosts.",
                rank=base,
            )
        )
        for i, kind in enumerate(kinds):
            out.append(
                _shape(
                    platform,
                    kind,
                    f"Real switches ({platform}) with a {kind} chassis",
                    title=f"{label} + {kind}",
                    blurb=f"{switches} with a {kind} chassis sending the traffic.",
                    rank=base + 1 + i,
                )
            )
    if NIC_HOST in installed:
        out.append(
            _shape(
                NIC_HOST,
                NIC_HOST,
                "A host with NICs cabled back to back",
                title="One multi-NIC host",
                blurb="A host whose NICs are cabled back to back; no switches.",
                rank=30,
            )
        )
    return sorted(out, key=lambda shape: shape.rank)


def endpoint_kind(site: SiteSpec | None) -> str:
    """Read a lab's endpoint kind back from its site.

    The chassis kind if the site declares one, else ``"nic-host"`` for the
    nic-host platform, else ``"linux-host"``. ``None`` (the built-in local
    site) is ``"linux-host"``.
    """
    if site is None:
        return LINUX_HOST
    if site.inventory is not None and site.inventory.chassis is not None:
        return site.inventory.chassis.kind
    if site.where == NIC_HOST:
        return NIC_HOST
    return LINUX_HOST
