import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from fabricgym import methodologies as ex
from fabricgym import reporting
from fabricgym._methodologies import record
from fabricgym._methodologies.record import LoadedExperiment
from fabricgym._methodologies.registry import MethodologyRegistry
from fabricgym._methodologies.values import METHODOLOGY_TAG


class SweepParams(BaseModel, extra="forbid"):
    values: list[int]
    repeats: int = 1
    label: str = "x"


def _slot_of(manifest):
    tags = manifest.get("tags") or {}
    if "sweep.value" not in tags:
        return None
    v = int(float(tags["sweep.value"]))
    return reporting.Slot(f"v-{v}", f"Value {v}", "pick", (v,))


def _plan(params, facts, done):
    steps = []
    for v in params.values:
        for r in range(params.repeats):
            steps.append(
                ex.Step(
                    f"v-{v}-{r + 1}",
                    reporting.Slot(f"v-{v}", f"Value {v}", "pick", (v,)),
                    {"sweep.value": str(v), "sweep.label": params.label},
                    ex.RegisteredWorkload("traffic", ("--duration", "1")),
                )
            )
    return ex.Next(tuple(steps), complete=True)


def make_methodology(**kw):
    base: dict[str, Any] = {
        "id": "test.sweep",
        "title": "Sweep",
        "params": SweepParams,
        "key": lambda p, t: f"sweep|{p.label}",
        "run_key": lambda m: (
            f"sweep|{(m.get('tags') or {}).get('sweep.label')}"
            if "sweep.value" in (m.get("tags") or {})
            else None
        ),
        "slot": _slot_of,
        "label": lambda m: "sweep",
        "plan": _plan,
        "report": "test.report",
    }
    base.update(kw)
    return ex.Methodology(**base)


@pytest.fixture
def registry():
    r = MethodologyRegistry()
    r.register(make_methodology())
    return r


@pytest.fixture
def write_record(tmp_path: Path, registry):
    """Create experiment ``c1`` in the ``results`` root, as `experiment create` writes it."""

    def write(
        *param_flags: str, name: str = "c1", target: str = "clos@lab", run_args=()
    ) -> LoadedExperiment:
        built = record.build_record(
            "test.sweep",
            name=name,
            target=target,
            param_flags=param_flags or ("values=[1, 2]",),
            run_args=run_args,
            root=tmp_path / "results",
            cwd=tmp_path,
            registry=registry,
        )
        return record.write_record(built)

    return write


@pytest.fixture
def results(tmp_path: Path):
    root = tmp_path / "results" / "runs"
    root.mkdir(parents=True)
    return root


def add_run(root: Path, run_id: str, tags: dict, *, manifest: bool = True) -> Path:
    d = root / run_id
    d.mkdir()
    if manifest:
        tags = {METHODOLOGY_TAG: "test.sweep", **tags}
        (d / "manifest.json").write_text(
            json.dumps({"run_id": run_id, "timestamp": run_id, "tags": tags})
        )
    return d
