"""Consistency invariants for cleanup-action mirroring.

For every CleanupAction registered:
  - There is exactly one subcommand at `fabricgym cleanup <name>`.
  - There is exactly one subcommand at `fabricgym <area> cleanup` where
    <area> matches the registered name.
  - Both subcommands resolve to the same handler object (identity check).
"""

from __future__ import annotations

import importlib

# Map registered cleanup name → top-level CLI group module + Typer app attribute.
# When a new area is added, extend this map.
AREA_TO_MODULE = {
    "fabric": ("fabricgym._cli.fabric", "fabric_app"),
    "telemetry": ("fabricgym._cli.telemetry", "telemetry_app"),
}


def _typer_command_callback(app, name_path: list[str]):
    """Walk a Typer app following sub-typer names; return the callback for the leaf command."""
    current_app = app
    for part in name_path[:-1]:
        sub = next((g for g in current_app.registered_groups if g.name == part), None)
        assert sub is not None, f"sub-typer {part} not found on app"
        current_app = sub.typer_instance
    leaf_name = name_path[-1]
    cmd = next((c for c in current_app.registered_commands if c.name == leaf_name), None)
    assert cmd is not None, f"command {leaf_name} not found at path {name_path}"
    return cmd.callback


def test_every_registered_action_has_top_level_mirror():
    from fabricgym._cli._cleanup_registry import all_cleanup_actions
    from fabricgym._cli.cleanup import cleanup_app

    actions = all_cleanup_actions()
    assert actions, "registry is empty — areas must self-register"

    cleanup_subcommand_names = {c.name for c in cleanup_app.registered_commands}
    for action in actions:
        assert action.name in cleanup_subcommand_names, (
            f"registered action '{action.name}' has no top-level cleanup command"
        )


def test_every_registered_action_has_local_mirror():
    """For each action, `<area> cleanup` exists on the area's Typer app."""
    from fabricgym._cli._cleanup_registry import all_cleanup_actions

    for action in all_cleanup_actions():
        assert action.name in AREA_TO_MODULE, (
            f"area '{action.name}' missing from AREA_TO_MODULE — extend the test map"
        )
        module_path, app_attr = AREA_TO_MODULE[action.name]
        module = importlib.import_module(module_path)
        app = getattr(module, app_attr)

        cb = _typer_command_callback(app, ["cleanup"])

        assert cb is action.handler, (
            f"local cleanup for '{action.name}' is a different callable than the registered handler"
        )


def test_top_level_cleanup_callbacks_match_registry_handlers():
    """`fabricgym cleanup <name>` callback IS the registered handler (identity)."""
    from fabricgym._cli._cleanup_registry import all_cleanup_actions
    from fabricgym._cli.cleanup import cleanup_app

    by_name = {c.name: c.callback for c in cleanup_app.registered_commands}
    for action in all_cleanup_actions():
        assert by_name[action.name] is action.handler, (
            f"top-level cleanup '{action.name}' callback differs from registered handler"
        )


def test_no_orphan_cleanup_verbs_outside_registry():
    """Walk every top-level Typer app; assert any subcommand named cleanup/destroy belongs to a registered action."""
    import fabricgym._cli.fabric as fabric_mod
    import fabricgym._cli.telemetry as telemetry_mod
    from fabricgym._cli._cleanup_registry import all_cleanup_actions

    registered_handlers = {a.handler for a in all_cleanup_actions()}

    apps_to_walk = [
        ("fabric", fabric_mod.fabric_app),
        ("telemetry", telemetry_mod.telemetry_app),
    ]

    for area, app in apps_to_walk:
        for cmd in app.registered_commands:
            if cmd.name in {"cleanup", "destroy"}:
                assert cmd.callback in registered_handlers, (
                    f"{area} {cmd.name} bypasses the registry"
                )
