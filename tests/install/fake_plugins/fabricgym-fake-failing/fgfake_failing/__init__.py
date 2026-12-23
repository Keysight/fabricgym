"""A setup component whose initialize step raises (D32.1)."""

from __future__ import annotations

from fabricgym.installation import SetupComponent, SetupContext


def install(ctx: SetupContext) -> None:
    (ctx.state_dir / "installed").write_text("yes\n")


def initialize(ctx: SetupContext) -> None:
    raise RuntimeError("fake initialize failed")


def check(ctx: SetupContext) -> list[str]:
    return [] if (ctx.state_dir / "initialized").is_file() else ["not initialized"]


COMPONENT = SetupComponent(
    name="fabricgym-fake-failing",
    title="failing",
    install=install,
    initialize=initialize,
    check=check,
)
