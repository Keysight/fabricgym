"""The demo methodology the grouping and catalog tests share: runs tagged
``demo.rig`` and ``demo.kind`` (plus ``demo.step`` for a step)."""

from pydantic import BaseModel

from fabricgym._methodologies.values import Methodology, Next
from fabricgym._reporting.slots import Slot


def demo_slot(manifest):
    tags = manifest["tags"]
    if tags["demo.kind"] == "base":
        return Slot("base", "Baseline", "combine", (0,))
    if tags["demo.kind"] == "step":
        step = int(tags["demo.step"])
        return Slot(f"step-{step}", f"Step {step}", "pick", (1, -step))
    return None


class DemoParams(BaseModel):
    pass


def demo_methodology(id="demo.m", *, slot=demo_slot, report="demo.report"):
    return Methodology(
        id=id,
        title="Demo",
        params=DemoParams,
        key=lambda p, t: "k",
        run_key=lambda m: (m.get("tags") or {}).get("demo.rig"),
        slot=slot,
        label=lambda m: f"rig {m['tags']['demo.rig']}",
        plan=lambda p, f, d: Next((), complete=True),
        report=report,
    )
