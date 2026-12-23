"""Verify telemetry cleanup is registered with the cleanup registry."""


def test_telemetry_cleanup_is_registered():
    from fabricgym._cli._cleanup_registry import all_cleanup_actions
    from fabricgym._cli.telemetry import telemetry_cleanup

    actions_by_name = {action.name: action for action in all_cleanup_actions()}
    assert "telemetry" in actions_by_name
    assert actions_by_name["telemetry"].handler is telemetry_cleanup
