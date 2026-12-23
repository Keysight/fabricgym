"""Render a built BoundTopology back to containerlab YAML, on stdout.

Helper for the demo scripts. This exists because there is no render-only CLI
verb: `fabricgym fabric deploy` renders and then deploys, which needs Docker
and a running lab. The demos want the rendered artifact alone, so they call the
same renderer the deployer does.

The chain mirrors ContainerlabDeployer.deploy — allocate an address plan from
the platform's addressing config, then render — and takes the platform mapping
from resolve_spec rather than reading the platform file directly, so any
spec-level or site-level addressing overlay is applied exactly as a real deploy
would apply it.

Usage (from the repo root):
    uv run python demos/render-clab.py <spec.yaml> <bound.yaml>
"""

from __future__ import annotations

import sys
from pathlib import Path

from fabricgym.application.fabric_resolver import resolve_spec
from fabricgym.domain.fabric.bound import BoundTopology
from fabricgym.domain.fabric.site import LOCAL_SITE
from fabricgym.infrastructure.fabric.addressing import AddressAllocator
from fabricgym.infrastructure.fabric.containerlab_renderer import ContainerlabRenderer


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(f"usage: {argv[0]} <spec.yaml> <bound.yaml>", file=sys.stderr)
        return 2
    spec_path, bound_path = Path(argv[1]), Path(argv[2])

    resolved = resolve_spec(spec_path, site=LOCAL_SITE, read_dirs=[Path("fabric")])
    bound = BoundTopology.load_yaml(bound_path)
    plan = AddressAllocator(resolved.platform_mapping.addressing).allocate(bound)
    rendered = ContainerlabRenderer(resolved.platform_mapping).render_full(bound, plan)
    sys.stdout.write(rendered.clab_yaml)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
