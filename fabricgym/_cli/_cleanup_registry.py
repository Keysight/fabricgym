"""Registry for cleanup actions surfaced under both `<area> cleanup` and `cleanup <area>`.

Each area module decorates its cleanup handler with `register_cleanup`. The
top-level `cleanup` Typer app builds its subcommands by iterating this
registry, so handler logic lives with its area's other subcommands and is
never duplicated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

Handler = Callable[..., None]
Planner = Callable[[], list[str]]
"""What an action's cleanup would do, as lines; reads state, changes nothing."""


@dataclass(frozen=True)
class CleanupAction:
    name: str
    summary: str
    handler: Handler
    depends_on: tuple[str, ...] = ()
    plan: Planner | None = None
    """Printed by `cleanup all --dry-run` under the summary, instead of running the handler."""


_REGISTRY: list[CleanupAction] = []


def register_cleanup(
    *,
    name: str,
    summary: str,
    depends_on: list[str] | tuple[str, ...] = (),
    plan: Planner | None = None,
) -> Callable[[Handler], Handler]:
    """Decorator. Appends a CleanupAction to the registry; returns fn unchanged."""

    def decorator(fn: Handler) -> Handler:
        if any(action.name == name for action in _REGISTRY):
            raise ValueError(f"Cleanup action '{name}' already registered")
        _REGISTRY.append(
            CleanupAction(
                name=name,
                summary=summary,
                handler=fn,
                depends_on=tuple(depends_on),
                plan=plan,
            )
        )
        return fn

    return decorator


def all_cleanup_actions() -> list[CleanupAction]:
    """Return a copy of all registered cleanup actions in registration order."""
    return list(_REGISTRY)
