"""``fabric build-status``: is each bound file what ``build`` would write today."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from fabricgym._cli.fabric import fabric_app
from tests.fabric_paths_helpers import pin, pinned_paths

REPO_FABRIC = Path(__file__).resolve().parents[3] / "fabric"
GOLDEN = Path(__file__).resolve().parents[2] / "fixtures" / "build_status"
runner = CliRunner()

_SITES = {
    "s1": "site: s1\nwhere: containerlab\n",
    # Allocation off, so a build leaves L3 empty (what an adopt run later fills).
    "s2": "site: s2\nwhere: containerlab\naddressing:\n  mode: adopt\n",
    # Plugin settings stamp the site's absolute directory into the bound.
    "s3": "site: s3\nwhere: containerlab\nplugins:\n  demo:\n    knob: 1\n",
}


def _make_lab(root: Path) -> Path:
    fabric = root / "fabric"
    (fabric / "specs").mkdir(parents=True)
    (fabric / "sites").mkdir()
    text = (REPO_FABRIC / "examples" / "p2p-linux.yaml").read_text()
    (fabric / "specs" / "f.yaml").write_text(text.replace("fabric: p2p-linux", "fabric: f"))
    for site, body in _SITES.items():
        (fabric / "sites" / f"{site}.yaml").write_text(body)
    return fabric


def _build(site: str, *extra: str) -> None:
    result = runner.invoke(fabric_app, ["build", "f", "--site", site, *extra])
    assert result.exit_code == 0, result.output


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # A long path, so a reason that embeds it would wrap if it were scraped from the console.
    fabric = _make_lab(tmp_path / "a-deliberately-long-lab-directory-name-for-wrapping-checks")
    pin(monkeypatch, pinned_paths(REPO_FABRIC, fabric))
    for site in _SITES:
        _build(site)
    return fabric


def _rows(*args: str) -> list[dict]:
    result = runner.invoke(fabric_app, ["build-status", *args])
    assert result.exit_code == 0, result.output
    rows: list[dict] = json.loads(result.output)
    return rows


def status(lab: Path, label: str) -> dict:
    (row,) = [r for r in _rows("--lab-dir", str(lab.parent)) if r["label"] == label]
    return row


@pytest.mark.unit
def test_fresh_build_is_current(lab):
    row = status(lab, "f@s1")
    assert (row["status"], row["reason"]) == ("current", None)
    assert (row["fabric"], row["site"]) == ("f", "s1")
    assert row["path"] == str(lab / "bound" / "f@s1.yaml")


@pytest.mark.unit
def test_edit_to_spec_is_stale(lab):
    spec = lab / "specs" / "f.yaml"
    spec.write_text(spec.read_text() + "addressing:\n  host_base: 10.9.0.0/16\n")
    row = status(lab, "f@s1")
    assert (row["status"], row["reason"]) == ("stale", None)


@pytest.mark.unit
def test_renamed_output_is_unresolvable(lab):
    shutil.copy(lab / "bound" / "f@s1.yaml", lab / "bound" / "other.yaml")
    assert status(lab, "other")["status"] == "unresolvable"


@pytest.mark.unit
def test_site_mismatch_is_unresolvable(lab):
    shutil.copy(lab / "bound" / "f@s1.yaml", lab / "bound" / "f@s9.yaml")
    row = status(lab, "f@s9")
    assert row["status"] == "unresolvable"
    assert row["reason"] and "\n" not in row["reason"]
    assert "s9" in row["reason"] and "s1" in row["reason"]


@pytest.mark.unit
def test_adopted_bound_is_adopted(lab):
    assert status(lab, "f@s2")["status"] == "current"
    path = lab / "bound" / "f@s2.yaml"
    data = yaml.safe_load(path.read_text())
    iface = data["nodes"][0]["interfaces"][0]
    iface["ip"], iface["prefix_len"] = "192.0.2.1", 31
    path.write_text(yaml.safe_dump(data))
    row = status(lab, "f@s2")
    assert row["status"] == "adopted"


@pytest.mark.unit
def test_moved_lab_reports_path_reason(lab, tmp_path, monkeypatch):
    assert status(lab, "f@s3")["status"] == "current"
    moved = tmp_path / "elsewhere" / lab.parent.name
    shutil.copytree(lab.parent, moved)
    pin(monkeypatch, pinned_paths(REPO_FABRIC, moved / "fabric"))
    row = status(moved / "fabric", "f@s3")
    assert (row["status"], row["reason"]) == ("stale", "absolute paths differ")
    assert status(moved / "fabric", "f@s1")["status"] == "current"


@pytest.mark.unit
def test_unloadable_bound_is_error_not_crash(lab):
    (lab / "bound" / "f@s1.yaml").write_text("not: a bound topology\n")
    row = status(lab, "f@s1")
    assert row["status"] == "error"
    assert row["reason"]


@pytest.mark.unit
def test_missing_spec_is_unresolvable(lab):
    (lab / "specs" / "f.yaml").unlink()
    row = status(lab, "f@s1")
    assert row["status"] == "unresolvable"
    # The row says what is missing, not every directory searched (the CLI error does that).
    assert row["reason"] == "no spec named 'f'"


@pytest.mark.unit
def test_missing_spec_cli_error_still_lists_searched_dirs(lab):
    (lab / "specs" / "f.yaml").unlink()
    result = runner.invoke(fabric_app, ["build", "f", "--site", "s1"])
    assert result.exit_code == 1
    assert "Could not resolve spec" in result.output and "Searched" in result.output


@pytest.mark.unit
def test_name_override_is_reproduced(lab):
    _build("s1", "--name", "renamed")
    assert status(lab, "f@s1")["status"] == "current"


@pytest.mark.unit
def test_no_args_lists_every_bound_and_writes_nothing(lab, tmp_path, monkeypatch):
    library = tmp_path / "library" / "fabric"
    shutil.copytree(
        REPO_FABRIC,
        library,
        ignore=shutil.ignore_patterns("bound", "deployed", "fabric.local.yaml"),
    )
    pin(monkeypatch, pinned_paths(library, lab))

    def snapshot() -> dict[Path, int]:
        return {
            p: p.stat().st_mtime_ns
            for root in (lab.parent, library.parent)
            for p in root.rglob("*")
        }

    files = sorted((lab / "bound").glob("*.yaml"))
    before = snapshot()
    rows = _rows("--lab-dir", str(lab.parent))
    assert [r["path"] for r in rows] == [str(p) for p in files]
    assert snapshot() == before


@pytest.mark.unit
def test_no_lab_dir_reads_the_workspace_library(tmp_path, monkeypatch):
    lib = tmp_path / "repo" / "fabric"
    shutil.copytree(
        REPO_FABRIC, lib, ignore=shutil.ignore_patterns("bound", "deployed", "fabric.local.yaml")
    )
    monkeypatch.chdir(tmp_path / "repo")
    (lib / "specs").mkdir(exist_ok=True)
    (lib / "sites").mkdir(exist_ok=True)
    text = (REPO_FABRIC / "examples" / "p2p-linux.yaml").read_text()
    (lib / "specs" / "f.yaml").write_text(text.replace("fabric: p2p-linux", "fabric: f"))
    (lib / "sites" / "s1.yaml").write_text(_SITES["s1"])
    pin(monkeypatch, pinned_paths(lib))
    _build("s1")
    (row,) = _rows()
    assert (row["label"], row["status"]) == ("f@s1", "current")


@pytest.mark.unit
def test_lab_dir_selects_lab(lab):
    rows = _rows("--lab-dir", str(lab.parent))
    assert {r["label"] for r in rows} == {"f@s1", "f@s2", "f@s3"}


@pytest.mark.unit
def test_named_bound_argument(lab):
    rows = _rows("f@s1", str(lab / "bound" / "f@s2.yaml"))
    assert [r["label"] for r in rows] == ["f@s1", "f@s2"]


@pytest.mark.unit
def test_bad_lab_dir_is_usage_error(lab, tmp_path):
    result = runner.invoke(fabric_app, ["build-status", "--lab-dir", str(tmp_path / "nope")])
    assert result.exit_code == 1


@pytest.mark.unit
@pytest.mark.parametrize("site", ["s1", "s2"])
def test_build_output_unchanged_by_refactor(lab, site):
    """Golden files were written through the CLI before ``_build_bound`` was lifted."""
    got = (
        (lab / "bound" / f"f@{site}.yaml").read_text().splitlines()[1:]
    )  # modeline is host-specific
    want = (GOLDEN / f"f@{site}.golden.yaml").read_text().splitlines()[1:]
    assert got == want


@pytest.mark.unit
def test_rebuild_that_raises_is_error_with_message(lab, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("the resolver exploded")

    monkeypatch.setattr("fabricgym._cli.fabric._build_bound", boom)
    row = status(lab, "f@s1")
    assert (row["status"], row["reason"]) == ("error", "the resolver exploded")


@pytest.mark.unit
@pytest.mark.parametrize("field", ["initial_config", "config_source"])
def test_only_node_path_fields_differing_reports_path_reason(lab, field):
    path = lab / "bound" / "f@s1.yaml"
    data = yaml.safe_load(path.read_text())
    data["nodes"][0][field] = "/old/lab/location/file"
    path.write_text(yaml.safe_dump(data))
    row = status(lab, "f@s1")
    assert (row["status"], row["reason"]) == ("stale", "absolute paths differ")


@pytest.mark.unit
def test_build_rejection_is_clean_exit_not_traceback(lab):
    (lab / "sites" / "s4.yaml").write_text(
        "site: s4\nwhere: containerlab\ncredentials:\n  user: someone\n"
    )
    result = runner.invoke(fabric_app, ["build", "f", "--site", "s4"])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "credentials-file label" in result.output
    assert not (lab / "bound" / "f@s4.yaml").exists()


_PYDANTIC_TAIL = "[type=int_parsing, input_value='a', input_type=str]"


@pytest.mark.unit
def test_build_error_keeps_bracketed_text(lab, monkeypatch):
    def reject(*args, **kwargs):
        raise ValueError(f"1 validation error for Site\nport\n  not an int {_PYDANTIC_TAIL}")

    monkeypatch.setattr("fabricgym._cli.fabric._build_bound_full", reject)
    result = runner.invoke(fabric_app, ["build", "f", "--site", "s1"])
    assert result.exit_code == 1
    assert _PYDANTIC_TAIL in result.output


@pytest.mark.unit
def test_lookup_failure_keeps_bracketed_text(lab, monkeypatch):
    from fabricgym._cli.fabric import _red

    def refuse(*args, **kwargs):
        raise _red(f"no such thing {_PYDANTIC_TAIL}")

    monkeypatch.setattr("fabricgym._cli.fabric._build_bound_full", refuse)
    result = runner.invoke(fabric_app, ["build", "f", "--site", "s1"])
    assert result.exit_code == 1
    assert _PYDANTIC_TAIL in result.output
