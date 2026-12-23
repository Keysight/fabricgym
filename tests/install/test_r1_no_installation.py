"""Route 1, "no installation": the message and exit status (docs/site/contributing/testing.md#install, route 1)."""

from __future__ import annotations

from ._container import Container


def test_a_command_that_needs_an_installation_says_how_to_make_one(installed: Container) -> None:
    r = installed.run("cd /tmp && fabricgym results list")
    assert r.code == 1
    assert r.err == (
        "No FabricGym installation found (looked for ./.fabricgym and ~/.fabricgym).\n"
        "Run: fabricgym setup\n"
    )
