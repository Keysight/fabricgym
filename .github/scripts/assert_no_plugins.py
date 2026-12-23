"""Fail when any distribution other than core registers a FabricGym entry point.

The public docs site documents whatever is installed in the build
environment: the CLI reference lists every registered workload, and the
plugin catalogs list every entry point. A public build must therefore run
in an environment holding core alone. CI syncs exactly from uv.lock, which
should already guarantee that; this script makes the guarantee checkable.

Run with the project's interpreter: `uv run --no-sync python <this file>`.
"""

from __future__ import annotations

import sys
from importlib.metadata import distributions

# fabricgym-docs is the in-repo site generator (docs-tools/); it registers no
# entry points today and is allowed if it ever does.
ALLOWED = {"fabricgym", "fabricgym-docs"}


def main() -> int:
    found: dict[str, set[str]] = {}
    for dist in distributions():
        name = dist.metadata["Name"]
        groups = {ep.group for ep in dist.entry_points if ep.group.startswith("fabricgym.")}
        if groups and name.lower() not in ALLOWED:
            found.setdefault(name, set()).update(groups)
    if not found:
        print("no FabricGym plugins installed: core only")
        return 0
    for name, groups in sorted(found.items()):
        print(f"plugin installed: {name} ({', '.join(sorted(groups))})", file=sys.stderr)
    print(
        "a public docs build must run in an environment with no plugins; "
        "sync exactly from uv.lock (uv sync --locked) in a fresh checkout",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
