"""Checks before the first step and after every step (docs/site/contributing/design/experiments.md#running)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from fabricgym._methodologies.values import Check, Problem


class CheckError(RuntimeError):
    """A check could not capture its reference."""


def capture_all(checks: Iterable[Check], target: Any, params: Any) -> dict[str, Any]:
    refs = {}
    for check in checks:
        try:
            refs[check.name] = check.capture(target, params)
        except Exception as exc:  # noqa: BLE001
            raise CheckError(f"check {check.name} could not capture its reference: {exc}") from exc
    return refs


def _verify(check: Check, target: Any, params: Any, ref: Any) -> list[Problem]:
    try:
        return list(check.verify(target, params, ref))
    except Exception as exc:  # noqa: BLE001 - an unreachable host is a failed check
        return [Problem(f"check raised: {exc}")]


def verify_all(
    checks: Iterable[Check],
    target: Any,
    params: Any,
    refs: dict[str, Any],
    *,
    sleep: Callable[[float], Any],
    echo: Callable[[str], Any],
) -> list[str]:
    left: list[str] = []
    for check in checks:
        ref = refs.get(check.name)
        found = _verify(check, target, params, ref)
        retries = check.settle.retries
        while found and retries and all(p.transient for p in found):
            echo(f"   {check.name}: {found[0].text}; checking again in {check.settle.wait_s:.0f} s")
            sleep(check.settle.wait_s)
            retries -= 1
            found = _verify(check, target, params, ref)
        left += [f"{check.name}: {p.text}" for p in found]
    return left
