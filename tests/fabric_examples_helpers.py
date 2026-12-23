"""Discover the shipped fabric examples and the site each one builds against.

Every ``fabric/examples/*.yaml`` is a single-file FabricSpec. One that lands on
a physical or nic-host site names its site in its header comment, as the
command a reader runs (``#   fabricgym fabric build <name> --site <site>``);
the rest build against the built-in ``local`` site. Reading the pairing from
that line keeps the header honest: a wrong site name fails the build.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

REPO_FABRIC = Path(__file__).resolve().parents[1] / "fabric"
EXAMPLES_DIR = REPO_FABRIC / "examples"
SITES_DIR = EXAMPLES_DIR / "sites"

_SITE_FLAG = re.compile(r"--site\s+(\S+)")


@dataclass(frozen=True)
class ShippedExample:
    spec: Path
    site: Path | None  # None == the built-in local site

    @property
    def name(self) -> str:
        return self.spec.stem


def _header(path: Path) -> list[str]:
    lines: list[str] = []
    for line in path.read_text().splitlines():
        if not line.startswith("#"):
            break
        lines.append(line)
    return lines


def shipped_examples() -> list[ShippedExample]:
    """Every example spec, paired with its site; raises if there are none."""
    examples: list[ShippedExample] = []
    for spec in sorted(EXAMPLES_DIR.glob("*.yaml")):
        sites = {m.group(1) for line in _header(spec) for m in _SITE_FLAG.finditer(line)}
        assert len(sites) <= 1, f"{spec.name}: header names more than one site: {sorted(sites)}"
        site = SITES_DIR / f"{sites.pop()}.yaml" if sites else None
        examples.append(ShippedExample(spec, site))
    assert examples, f"no fabric examples found under {EXAMPLES_DIR}"
    return examples
