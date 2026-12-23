"""Link failure as `fabricgym experiment create` and `run` against a live containerlab fabric (fast-BGP Clos).

The first end-to-end exercise of the experiment record, target resolution, a real
child `fabricgym experiment step`, read-back and resume.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from fabricgym._methodologies.link_failure.definition import LOCATION_TAG
from fabricgym._methodologies.link_failure.methodology import failure_locations
from fabricgym._methodologies.values import EXPERIMENT_TAG
from fabricgym._reporting.workspace import catalog

from .harness import docker_exec, run_cli

pytestmark = pytest.mark.clab

RUN_TIMEOUT = 1800


def _finished(results: Path) -> dict[str, dict]:
    if not (results / "runs").is_dir():
        return {}
    return {
        e.run_id: e.manifest or {} for e in catalog.scan(results / "runs") if e.state == "finished"
    }


def test_every_location_one_cycle_through_an_experiment_record(link_failure_lab, tmp_path):
    lab = link_failure_lab
    locations = failure_locations(lab.deployed)
    experiment = f"lf-test-{uuid.uuid4().hex[:8]}"
    results = tmp_path / "results"
    env = {"FABRICGYM_RESULTS_ROOT": str(results)}

    # The sandbox is the children's cwd, so the library-only ledger lands under
    # <sandbox>/fabric, not the developer's lab dirs.
    target = lab.sandbox / "artifacts" / lab.scenario.name / "deployed.yaml"
    created = run_cli(
        [
            "experiment", "create", "fabricgym.link_failure",
            "--name", experiment,
            "--target", str(target),
            "--param", "cycles=1",
            "--param", "steady_per_cycle=2",
            "--param", "nbytes=4G",
            "--param", "min_down_s=0.5",
            "--param", "converge_timeout_s=120",
        ],
        cwd=lab.sandbox,
        timeout=600,
        env=env,
    )  # fmt: skip
    assert created.returncode == 0, f"stdout:\n{created.stdout}\nstderr:\n{created.stderr}"

    r = run_cli(["experiment", "run", experiment], cwd=lab.sandbox, timeout=RUN_TIMEOUT, env=env)
    out = results / "experiments" / experiment
    assert r.returncode == 0, f"stdout:\n{r.stdout}\nstderr:\n{r.stderr}\n" + "".join(
        f"--- {p.name} ---\n{p.read_text()}" for p in sorted((out / "logs").glob("*"))
    )

    runs = _finished(results)
    tags = [m["tags"] for m in runs.values()]
    assert sorted(t[LOCATION_TAG] for t in tags) == sorted(loc.slug for loc in locations)
    assert all(t[EXPERIMENT_TAG] == experiment for t in tags)
    assert all(t["fabricgym.methodology"] == "fabricgym.link_failure" for t in tags)
    assert sorted(t["failure_location"] for t in tags) == sorted(loc.label for loc in locations)
    for run_id in runs:
        [path] = (results / "runs" / run_id).rglob("summary.json")
        summary = json.loads(path.read_text())
        assert summary["fault_n"] == 1 and summary["steady_n"] == 1  # first steady is warm-up

    # The log's last plan event says the plan will add nothing more.
    events = [
        json.loads(line) for line in (out / "experiment.jsonl").read_text().splitlines() if line
    ]
    plans = [e for e in events if e["event"] == "plan"]
    assert plans and plans[-1]["complete"] is True

    # Every link was put back, and the ledger holds nothing open.
    for loc in locations:
        state = docker_exec(
            lab.container(loc.node), "cat", f"/sys/class/net/{loc.interface}/operstate"
        ).stdout.strip()
        assert state == "up", loc.label
    ledger = lab.sandbox / "fabric" / "impairments" / f"{lab.deployed.name}.yaml"
    assert not ledger.exists()

    # The store already satisfies every step, so a second invocation runs nothing.
    again = run_cli(["experiment", "run", experiment], cwd=lab.sandbox, timeout=600, env=env)
    assert again.returncode == 0, f"stdout:\n{again.stdout}\nstderr:\n{again.stderr}"
    assert set(_finished(results)) == set(runs)
