"""`fabricgym lab status`."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from fabricgym._application.lab_status import LabStatus
from fabricgym._cli.lab import lab_app
from fabricgym._cli.main import app

pytestmark = pytest.mark.unit
runner = CliRunner()


def _status(root: Path) -> LabStatus:
    result = runner.invoke(lab_app, ["status", "--lab-dir", str(root), "--json"])
    assert result.exit_code == 0, result.output
    return LabStatus.model_validate(json.loads(result.output))


def test_json_is_the_lab_status_model(make_lab: Callable[[str], Path]):
    root = make_lab("clab-min")
    status = _status(root)
    assert status.format == 2 and status.lab_dir == str(root)
    assert [(p.fabric, p.site) for p in status.pipelines] == [("lab1", "local")]


def test_build_status_decides_build(make_lab: Callable[[str], Path]):
    """The real `fabric build-status` check: a fresh build is done, an edited spec is not."""
    root = make_lab("clab-min")
    built = runner.invoke(app, ["fabric", "build", "lab1", "--lab-dir", str(root)])
    assert built.exit_code == 0, built.output
    steps = {s.id: s.state for s in _status(root).pipelines[0].steps}
    assert steps["build"] == "done" and steps["smoke"] == "next"
    spec = root / "fabric/specs/lab1.yaml"
    spec.write_text(spec.read_text().replace("hosts: 2", "hosts: 3"))
    steps = {s.id: s.state for s in _status(root).pipelines[0].steps}
    assert steps["build"] == "next"


def test_text_is_a_checklist_with_fixes(make_lab: Callable[[str], Path]):
    root = make_lab("tgen-partial")
    result = runner.invoke(lab_app, ["status", "--lab-dir", str(root)])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "tgen1@tgen1" in out
    assert "✓ shape" in out and "→ first-test" in out and "· details" in out
    assert "✗" not in out  # blocked is not failed: a neutral mark
    assert "credentials/lab-store.yaml" in out
    assert f"fabricgym credentials init lab-store --lab-dir {root}" in out


def test_text_names_the_smoke_run(make_lab: Callable[[str], Path]):
    root = make_lab("clab-min")
    runner.invoke(app, ["fabric", "build", "lab1", "--lab-dir", str(root)])
    out = runner.invoke(lab_app, ["status", "--lab-dir", str(root)]).output
    bound = root / "fabric/bound/lab1.yaml"
    assert f"fabricgym run traffic -t {bound} --duration 5 --tags smoke=true" in out
    assert "– discover" in out


def test_a_lab_in_any_state_exits_0(make_lab: Callable[[str], Path]):
    root = make_lab("tgen-partial")
    (root / "fabric/sites/tgen1.yaml").write_text("not: [valid\n")
    result = runner.invoke(lab_app, ["status", "--lab-dir", str(root), "--json"])
    assert result.exit_code == 0, result.output


def test_an_unknown_lab_exits_1(make_lab, tmp_path):
    make_lab("clab-min")
    result = runner.invoke(lab_app, ["status", "--lab-dir", str(tmp_path / "nowhere")])
    assert result.exit_code == 1
    assert "not a configured lab dir" in result.output


def test_text_names_the_endpoint_no_workload_drives(make_lab):
    root = make_lab("tgen-partial")
    out = runner.invoke(lab_app, ["status", "--lab-dir", str(root)]).output
    assert "no installed workload drives tgen-x endpoints on physical-l2" in out


def test_text_says_a_broken_site_does_not_load(make_lab):
    root = make_lab("tgen-partial")
    site = root / "fabric/sites/tgen1.yaml"
    site.write_text(site.read_text() + "bogus: 1\n")
    out = runner.invoke(lab_app, ["status", "--lab-dir", str(root)]).output
    assert "site sites/tgen1.yaml does not load" in out
    assert "no installed workload drives" not in out


SECRET = "s3cr3t-hunter2"


def _all_output(root: Path) -> str:
    as_json = runner.invoke(lab_app, ["status", "--lab-dir", str(root), "--json"])
    as_text = runner.invoke(lab_app, ["status", "--lab-dir", str(root)])
    assert as_json.exit_code == 0 and as_text.exit_code == 0
    return as_json.output + as_text.output


def _physical(make_lab: Callable[[str], Path]) -> Path:
    root = make_lab("physical-complete")
    (root / "fabric/bound/lab1@lab1.yaml").unlink()  # no real build-status run needed
    return root


def test_a_malformed_store_quotes_none_of_its_content(make_lab):
    root = _physical(make_lab)
    (root / "fabric/credentials/lab1.yaml").write_text(
        f"credentials:\n  switch-admin:\n    method: password\n    password: {SECRET}: x\n"
    )
    out = _all_output(root)
    assert SECRET not in out
    status = LabStatus.model_validate(
        json.loads(runner.invoke(lab_app, ["status", "--lab-dir", str(root), "--json"]).output)
    )
    store = next(n for n in status.pipelines[0].needs if n.field == "credentials")
    assert store.state == "broken" and "line 4" in store.reason


def test_an_invalid_store_quotes_none_of_its_values(make_lab):
    root = _physical(make_lab)
    (root / "fabric/credentials/lab1.yaml").write_text(
        "credentials:\n"
        f"  switch-admin: {{ method: password, username: admin, password: {{ v: {SECRET} }} }}\n"
        f"  other: {{ method: {SECRET}-method }}\n"
    )
    assert SECRET not in _all_output(root)


def test_an_invalid_site_quotes_none_of_its_values(make_lab):
    root = _physical(make_lab)
    site = root / "fabric/sites/lab1.yaml"
    site.write_text(site.read_text() + f"ssh_host: [{SECRET}]\n")
    out = _all_output(root)
    assert SECRET not in out and "ssh_host" in out


def test_a_malformed_lab_file_warns_without_its_content(make_lab):
    root = _physical(make_lab)
    (root / "fabric/bound/lab1@lab1.yaml").write_text(f"name: lab1\npassword: {SECRET}: x\n")
    (root / "fabric/deployed").mkdir()
    (root / "fabric/deployed/lab1@lab1.yaml").write_text(f"token: {SECRET}: x\n")
    status = LabStatus.model_validate(
        json.loads(runner.invoke(lab_app, ["status", "--lab-dir", str(root), "--json"]).output)
    )
    bound_warnings = [w for w in status.warnings if "bound/lab1@lab1.yaml" in w]
    deployed_warnings = [w for w in status.warnings if "deployed/lab1@lab1.yaml" in w]
    assert len(bound_warnings) == 1 and len(deployed_warnings) == 1, status.warnings
    assert "line 2" in bound_warnings[0]
    assert SECRET not in _all_output(root)


def test_smoke_runs_are_read_from_the_results_root(make_lab: Callable[[str], Path], tmp_path):
    root = make_lab("clab-min")
    (root / "fabric/bound").mkdir()
    (root / "fabric/bound/lab1.yaml").write_text(
        "name: lab1\ntemplate: point_to_point\nparams: {}\nplatform: containerlab\n"
        "nodes: []\nlinks: []\n"
    )
    run_dir = tmp_path / "results" / "runs" / "2026-11-24T01-00-00"
    run_dir.mkdir(parents=True)
    (run_dir / "manifest.json").write_text(
        json.dumps(
            {
                "id": 3,
                "run_id": run_dir.name,
                "timestamp": "2026-11-24T01:00:00+00:00",
                "tags": {"smoke": True, "workload": "fabricgym.traffic"},
                "metrics": {"raw_metrics": {"throughput_gbps": 9.0}},
                "topology": {
                    "source": {
                        "lab_dir": str(root),
                        "path": "bound/lab1.yaml",
                        "deployed_at": "2026-11-24T00:00:00+00:00",
                    }
                },
            }
        )
    )
    smoke = _status(root).pipelines[0].smoke
    assert smoke is not None and smoke.result_id == 3 and smoke.traffic


def test_text_names_the_featured_lab_types_for_a_lab_with_none(
    make_lab: Callable[[str], Path],
):
    from fabricgym._application.lab_types import offered_shapes
    from fabricgym._cli.fabric import _paths, _write_target
    from fabricgym._infrastructure.fabric.nos_registry import NosRegistry

    root = make_lab("empty")
    registry = NosRegistry()
    registry.discover_plugins()
    paths = _paths()
    read_dirs = list(paths.scoped_read_dirs(_write_target(root)))
    featured = [s.title for s in offered_shapes(read_dirs, registry) if s.featured]
    assert featured
    result = runner.invoke(lab_app, ["status", "--lab-dir", str(root)])
    assert result.exit_code == 0, result.output
    assert (
        f"No lab type yet ({', '.join(featured)}…): the lab has no spec to read it from."
        in result.output
    )


@pytest.mark.parametrize(
    ("lab", "blockers"),
    [
        ("empty", []),
        (
            "stray-clab-site",
            ["sites/clab.yaml is not used in any pipeline; remove it or pair it first"],
        ),
        ("clab-min", ["the lab already has a lab type"]),
    ],
)
def test_json_says_why_lab_init_may_not_run(
    make_lab: Callable[[str], Path], lab: str, blockers: list[str]
):
    root = make_lab(lab)
    result = runner.invoke(lab_app, ["status", "--lab-dir", str(root), "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["init_blockers"] == blockers
