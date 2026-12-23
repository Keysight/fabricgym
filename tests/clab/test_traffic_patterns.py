"""Every built-in traffic workload, once, on a real containerlab fabric.

`traffic --pattern {pairs,bisection,incast,ring,all-to-all}` and
`connectivity` run through `fabricgym run` against the deployed
containerlab-linux-bgp lab. Each must exit 0, record a positive throughput in
its manifest, and write a `flows.csv` with one row per planned flow. The
planned flows come from the pattern planner itself over the lab's hosts and
leaves, so the expected count follows the lab rather than a literal.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fabricgym._application.traffic_patterns import Pattern, PatternError, host_leaves, plan
from fabricgym._application.traffic_results import read_flow_table
from fabricgym._reporting.workspace import catalog

from .harness import run_cli

pytestmark = pytest.mark.clab

DURATION = 3  # seconds per timed flow
FIXED_MB = "1"  # megabytes per flow for the fixed-bytes patterns
RUN_TIMEOUT = 1800

# (id, workload command and options, pattern the planner expands it to)
CASES = [
    ("pairs", ["traffic", "--duration", str(DURATION)], Pattern.PAIRS),
    (
        "bisection",
        ["traffic", "--pattern", "bisection", "--duration", str(DURATION)],
        Pattern.BISECTION,
    ),
    (
        "incast",
        ["traffic", "--pattern", "incast", "--duration", str(DURATION)],
        Pattern.INCAST,
    ),
    ("ring", ["traffic", "--pattern", "ring", "--sizes", FIXED_MB], Pattern.RING),
    (
        "all-to-all",
        ["traffic", "--pattern", "all-to-all", "--sizes", FIXED_MB],
        Pattern.ALL_TO_ALL,
    ),
    ("connectivity", ["connectivity"], Pattern.PAIRS),
]


def _planned_flows(lab, pattern: Pattern) -> int:
    """Flows the planner puts on the lab's hosts, repetitions and sizes being one each."""
    leaves = host_leaves(lab.deployed)
    try:
        the_plan = plan(pattern, sorted(leaves), leaves)
    except PatternError as exc:
        pytest.fail(f"{lab.scenario.name} cannot carry {pattern.value}: {exc}")
    return sum(len(phase) for phase in the_plan.phases)


@pytest.mark.parametrize(("command", "pattern"), [c[1:] for c in CASES], ids=[c[0] for c in CASES])
def test_traffic_workload_runs_on_a_real_lab(linux_bgp_lab, tmp_path, command, pattern):
    lab = linux_bgp_lab
    expected = _planned_flows(lab, pattern)
    assert expected > 0
    target = lab.sandbox / "artifacts" / lab.scenario.name / "deployed.yaml"
    results = tmp_path / "results"
    env = {"FABRICGYM_RESULTS_ROOT": str(results)}

    r = run_cli(
        ["run", *command, "--topology", str(target)], cwd=lab.sandbox, timeout=RUN_TIMEOUT, env=env
    )
    assert r.returncode == 0, f"stdout:\n{r.stdout}\nstderr:\n{r.stderr}"

    [entry] = catalog.scan(results / "runs")
    assert entry.state == "finished", entry.reason
    assert entry.manifest is not None
    raw = entry.manifest["metrics"]["raw_metrics"]
    assert raw["effective_bandwidth_gbps"] > 0, raw
    assert raw["throughput_gbps"] > 0, raw

    flows = entry.path / "artifacts" / "flows.csv"
    assert flows.is_file(), f"no flows.csv under {entry.path}; manifest artifacts: " + json.dumps(
        entry.manifest.get("artifacts")
    )
    rows = [row for row in read_flow_table(Path(flows)) if row["status"] != "idle"]
    assert len(rows) == expected, f"{len(rows)} flow rows, planned {expected}:\n{flows.read_text()}"
