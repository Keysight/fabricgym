"""The lab types a lab is offered: the shapes for what is installed right now.

Shared by ``lab choices`` and ``lab status`` so both discover the installed
platforms and chassis kinds one way. Imports neither the ``lab_status``
package nor ``lab_types``/``lab_choices``, which import it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from fabricgym._application.fabric_defaults import EMULATOR_NOS
from fabricgym._domain.fabric.layout import kind_named
from fabricgym._domain.fabric.shapes import Shape, shapes
from fabricgym._infrastructure.fabric.nos_registry import NosRegistry


def installed_platforms(read_dirs: Sequence[Path]) -> set[str]:
    """The platform names that have a platform file in any of the ``fabric/`` dirs."""
    out: set[str] = set()
    for fabric_dir in read_dirs:
        for pattern in kind_named("platform").patterns:
            glob = "*".join(re.split(r"\{\w+\}", pattern.template))
            for path in sorted(fabric_dir.glob(glob)):
                parts = pattern.match(path.relative_to(fabric_dir).as_posix())
                if parts is not None and path.is_file():
                    out.add(next(iter(parts.values())))
    return out


def installed_chassis_kinds(nos_registry: NosRegistry) -> list[str]:
    """The emulator chassis tokens the installed NOS plugins provide."""
    return [
        token
        for defn in nos_registry.definitions()
        for token in sorted(defn.nos_tokens & EMULATOR_NOS)
    ]


def offered_shapes(read_dirs: Sequence[Path], nos_registry: NosRegistry) -> list[Shape]:
    """The lab types offered for the installed platforms and chassis kinds, by rank."""
    return shapes(installed_platforms(read_dirs), installed_chassis_kinds(nos_registry))


__all__ = ["installed_chassis_kinds", "installed_platforms", "offered_shapes"]
