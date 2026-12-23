"""Pin plugin discovery to core for the whole test session.

Workload, template, impairment, methodology, report, panel, source and setup
discovery all read ``importlib.metadata``, so a plugin installed in the venv
(a sibling checkout, a vendor package) changes what the tests see: hundreds of
tests then pass against the plugin's entries as well as core's, and a test can
pass only with, or only without, one installed. Importing this module replaces

- ``importlib.metadata.entry_points`` with one that drops every ``fabricgym.*``
  entry point not published by core, and
- ``importlib.metadata.distributions`` with one that drops every distribution
  other than core that publishes a ``fabricgym.*`` entry point,

so every venv gives the suite core's registries alone. Other groups
(``console_scripts``, ``pytest11``) are untouched.

It must run before anything imports fabricgym: the default registries cache
what they discover for the life of the process, collection imports modules
that discover at import time, and two modules bind ``entry_points`` by name
when they are imported. ``tests/conftest.py`` imports it first, and importing
it after fabricgym is an error.

A test that exercises discovery itself patches ``entry_points`` with its own
fakes (``monkeypatch.setattr``), which replaces this for that test only. In
CLI subprocesses the venv's real plugins are visible; this pin is in-process.
"""

from __future__ import annotations

import importlib.metadata as metadata
import sys
from collections.abc import Iterator
from typing import Any

CORE = "fabricgym"
_PREFIX = "fabricgym."

_real_entry_points = metadata.entry_points
_real_distributions = metadata.distributions


def _is_core(ep: metadata.EntryPoint) -> bool:
    dist = getattr(ep, "dist", None)
    return dist is not None and dist.metadata["Name"] == CORE


def core_only_entry_points(**params: Any) -> metadata.EntryPoints:
    """``importlib.metadata.entry_points``, without other distributions' ``fabricgym.*`` entries."""
    found = _real_entry_points(**params)
    return metadata.EntryPoints(
        ep for ep in found if not ep.group.startswith(_PREFIX) or _is_core(ep)
    )


def core_only_distributions(**params: Any) -> Iterator[metadata.Distribution]:
    """``importlib.metadata.distributions``, without the FabricGym plugins."""
    for dist in _real_distributions(**params):
        if dist.metadata["Name"] == CORE or not any(
            ep.group.startswith(_PREFIX) for ep in dist.entry_points
        ):
            yield dist


def plugins_hidden() -> list[str]:
    """The installed distributions this pin hides from the suite, by name."""
    return sorted(
        {
            dist.metadata["Name"]
            for dist in _real_distributions()
            if dist.metadata["Name"] != CORE
            and any(ep.group.startswith(_PREFIX) for ep in dist.entry_points)
        }
    )


_loaded = sorted(m for m in sys.modules if m == CORE or m.startswith(CORE + "."))
if _loaded:
    raise RuntimeError(
        "tests/_core_only_entry_points.py must be imported before fabricgym, "
        f"but these are already loaded: {', '.join(_loaded[:5])}"
    )

metadata.entry_points = core_only_entry_points  # type: ignore[assignment]
metadata.distributions = core_only_distributions  # type: ignore[assignment]
