"""A setup component through the public seam only (docs/site/seams/setup.md)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from fabricgym.installation import Question, SetupComponent, SetupContext

_PAYLOAD = Path(__file__).resolve().parent / "_payload"


def shipped() -> Mapping[str, Path]:
    return {p.relative_to(_PAYLOAD).as_posix(): p for p in sorted(_PAYLOAD.rglob("*.yaml"))}


def install(ctx: SetupContext) -> None:
    (ctx.state_dir / "installed").write_text("yes\n")


def initialize(ctx: SetupContext) -> None:
    (ctx.state_dir / "initialized").write_text("yes\n")


def check(ctx: SetupContext) -> list[str]:
    return [] if (ctx.state_dir / "initialized").is_file() else ["not initialized"]


COMPONENT = SetupComponent(
    name="fabricgym-fake-component",
    title="fake",
    shipped=shipped,
    install=install,
    initialize=initialize,
    check=check,
    questions=(Question("fake.greeting", "Greeting for the fake plugin", "hello"),),
)
