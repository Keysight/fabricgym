"""The documentation gates.

Errors fail at once: a malformed or impossible version, two Since: lines,
a member tagged earlier than its parent, an unresolved or ambiguous link,
an undeclared dual export or surface, md2html warnings. Missing docstrings
and missing versions are a ratchet instead: the count stored in
docstring-baseline.txt may only go down, and the backfill takes it to zero.
Detail is a second ratchet, in detail-baseline.txt: undescribed members and
objects with no body (detail_gaps).
"""

from __future__ import annotations

import os
from collections import Counter
from importlib.metadata import version as dist_version
from pathlib import Path
from typing import Any

from .assemble import BuildOptions, stage_pages
from .collect_api import Api, collect_api
from .docstrings import VERSION_RE

REPO = Path(__file__).resolve().parents[2]
# The summary a docstring was seeded with when every export was first
# versioned; it counts as missing until someone writes a real one.
PLACEHOLDER = "Undocumented."
BASELINE = REPO / "docs-tools" / "docstring-baseline.txt"
DETAIL_BASELINE = REPO / "docs-tools" / "detail-baseline.txt"
# Kinds a summary describes in full; a body would be filler.
_NO_BODY_NEEDED = frozenset({"constant", "enum", "exception", "type alias"})


def _key(v: str) -> tuple[int, ...]:
    """Sort key of a version like v0.16.0; a +local or .dev suffix is ignored."""
    core = v.lstrip("v").split("+")[0].split(".dev")[0]
    return tuple(int(x) for x in core.split("."))


def _next_releases(version: str) -> set[tuple[int, ...]]:
    """The releases that can follow version: its next patch, minor and major."""
    major, minor, patch = _key(version)
    return {(major, minor, patch + 1), (major, minor + 1, 0), (major + 1, 0, 0)}


def is_release_build() -> bool:
    """True in a tag build, where the version being built is the release itself.

    GitHub Actions sets GITHUB_REF_TYPE to "tag" on a tag push.
    """
    return os.environ.get("GITHUB_REF_TYPE") == "tag"


def problems(api: Api, version: str, *, release: bool = False) -> tuple[list[str], int]:
    """Version errors and the count of undocumented exports.

    Between releases (release False) an export may carry the version of the
    release that will ship it, the next patch, minor or major after version,
    so work pushed ahead of its release bump passes. A release build, and a
    .dev version (which already names the release it builds), allow nothing
    newer than version itself.
    """
    errors: list[str] = []
    missing = 0
    exact = release or ".dev" in version
    allowed_ahead = set() if exact else _next_releases(version)

    def check_one(name: str, doc: Any) -> bool:
        """The version rules for one object or member; True when its Since is usable."""
        if doc.since_count > 1:
            errors.append(f"{name} has {doc.since_count} Since: lines; keep one")
        if doc.since is None:
            return False
        if not VERSION_RE.match(doc.since):
            errors.append(f"{name} Since: {doc.since!r} is not a version like v0.16.0")
            return False
        if _key(doc.since) > _key(version) and _key(doc.since) not in allowed_ahead:
            if exact:
                errors.append(
                    f"{name} Since: {doc.since} is newer than the version being built, {version}"
                )
            else:
                errors.append(
                    f"{name} Since: {doc.since} is newer than the next release after "
                    f"{version} (its next patch, minor or major)"
                )
        return True

    for o in api.objects:
        if not o.doc.summary or o.doc.summary == PLACEHOLDER or o.doc.since is None:
            missing += 1
        parent_ok = check_one(o.qualname, o.doc)
        for m in (*o.fields, *o.methods, *o.params):
            member_ok = check_one(f"{o.qualname}.{m.name}", m.doc)
            if (
                parent_ok
                and member_ok
                and o.doc.since
                and m.doc.since
                and _key(m.doc.since) < _key(o.doc.since)
            ):
                errors.append(
                    f"{o.qualname}.{m.name} Since: {m.doc.since} is earlier than its parent's, {o.doc.since}"
                )
    return errors, missing


def detail_gaps(api: Api) -> Counter[str]:
    """What the detail ratchet counts: members with no description, by kind,
    and objects with neither a body nor an example. Constants, enums,
    exceptions and type aliases need no body."""
    gaps: Counter[str] = Counter({"fields": 0, "methods": 0, "parameters": 0, "bodies": 0})
    for o in api.objects:
        if o.kind not in _NO_BODY_NEEDED and not o.doc.has_detail:
            gaps["bodies"] += 1
        for group, members in (
            ("fields", o.fields),
            ("methods", o.methods),
            ("parameters", o.params),
        ):
            gaps[group] += sum(1 for m in members if m.doc.summary in ("", PLACEHOLDER))
    return gaps


def run() -> int:
    version = "v" + dist_version("fabricgym")
    api = collect_api()
    errors, missing = problems(api, version, release=is_release_build())
    errors += stage_pages(BuildOptions()).errors
    ceiling = int(BASELINE.read_text().strip())
    if missing > ceiling:
        errors.append(
            f"{missing} exports lack a docstring summary or a Since: line; the baseline allows {ceiling}"
        )
    elif missing < ceiling:
        print(
            f"fabricgym-docs: {missing} undocumented exports, below the baseline of {ceiling}: "
            f"lower {BASELINE.relative_to(REPO)} to {missing} to lock the gain in"
        )
    gaps = detail_gaps(api)
    total = sum(gaps.values())
    detail_ceiling = int(DETAIL_BASELINE.read_text().strip())
    breakdown = ", ".join(f"{n} {k}" for k, n in gaps.items())
    if total > detail_ceiling:
        errors.append(
            f"{total} detail gaps ({breakdown}); the baseline allows {detail_ceiling}: "
            "describe the member or give the object a body"
        )
    elif total < detail_ceiling:
        print(
            f"fabricgym-docs: {total} detail gaps ({breakdown}), below the baseline of "
            f"{detail_ceiling}: lower {DETAIL_BASELINE.relative_to(REPO)} to {total} to lock the gain in"
        )
    for e in errors:
        print(f"fabricgym-docs: {e}")
    return 1 if errors else 0
