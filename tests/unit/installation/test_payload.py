"""The payload source and manifest (docs/site/contributing/design/installation.md#d12)."""

import shutil
import tomllib
import zipfile
from pathlib import Path

import pytest

from fabricgym._config.installation import payload
from fabricgym._config.installation.payload import (
    PACKAGED_ASSETS,
    SHIPPED,
    PayloadSource,
    file_hash,
    fingerprint,
    is_editable,
    payload_source,
    shipped_files,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
FORBIDDEN_PARTS = ("__pycache__", ".DS_Store")


def is_personal(name: str) -> bool:
    """True for a file that belongs to the user, not to the payload."""
    path = Path(name)
    if ".local." in path.name and not path.name.endswith(".example"):
        return True
    return path.suffix in {".backup", ".pyc"} or any(p in FORBIDDEN_PARTS for p in path.parts)


def test_tree_source_in_a_clone() -> None:
    source = payload_source()
    assert source == PayloadSource(REPO, "tree")
    assert is_editable()


def test_shipped_files_exclude_dashboards_demos_notebooks_containerlab() -> None:
    names = shipped_files(payload_source())
    for top in ("dashboards", "demos", "notebooks", "containerlab"):
        assert not any(n.split("/")[0] == top for n in names)
    for sample in ("bound", "deployed", "credentials"):
        assert not any(n.startswith(f"fabric/{sample}/") for n in names)


def test_shipped_files_include_config_defaults_and_examples() -> None:
    names = shipped_files(payload_source())
    for expected in (
        "config/fabricgym.yaml",
        "config/port_forward.yaml",
        "config/labs.yaml.example",
        "config/fabricgym.local.yaml.example",
        "fabric/platforms/physical.yaml",
        "telemetry/docker-compose.yml",
    ):
        assert expected in names
    assert all(path.is_file() and path.is_absolute() for path in names.values())


def test_the_port_forward_template_is_the_one_its_loader_reads() -> None:
    """The shipped template is YAML in the loader's schema; the JSON one no loader read is gone."""
    import yaml

    from fabricgym._infrastructure.telemetry.port_forward_models import PortForwardConfig

    names = shipped_files(payload_source())
    assert "config/port_forward.local.json.example" not in names
    template = names["config/port_forward.local.yaml.example"]
    config = PortForwardConfig(**yaml.safe_load(template.read_text()))
    assert config.hosts, "the template's example host should parse as a host entry"


def test_shipped_files_leave_out_the_users_personal_files() -> None:
    assert not [n for n in shipped_files(payload_source()) if is_personal(n)]


def test_personal_files_on_disk_are_not_shipped(tmp_path: Path) -> None:
    for rel in (
        "config/fabricgym.yaml",
        "config/fabricgym.local.yaml",
        "config/fabricgym.local.yaml.backup",
        "config/labs.yaml.example",
        "fabric/profiles/a.yaml",
        "fabric/profiles/__pycache__/a.pyc",
        "fabric/.DS_Store",
        "fabric/fabric.local.yaml",
    ):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x")
    names = set(shipped_files(PayloadSource(tmp_path, "tree")))
    assert names == {"config/fabricgym.yaml", "config/labs.yaml.example", "fabric/profiles/a.yaml"}


def test_generated_telemetry_files_are_not_shipped(tmp_path: Path) -> None:
    """FabricGym writes gnmic.yaml (with device credentials) and the generated
    Prometheus scrape config into the workspace's telemetry/; in a clone that
    is the repository, so they and any stray file there must not ship."""
    for rel in (
        "telemetry/docker-compose.yml",
        "telemetry/prometheus/prometheus.yml",
        "telemetry/gnmic.yaml",
        "telemetry/prometheus/scrape.d/gnmic.yml",
        "telemetry/prometheus/prometheus.yml.bak",
        "telemetry/someones_stray.yml",
    ):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x")
    names = set(shipped_files(PayloadSource(tmp_path, "tree")))
    assert names == {"telemetry/docker-compose.yml", "telemetry/prometheus/prometheus.yml"}


def test_every_tracked_telemetry_file_ships() -> None:
    """The telemetry payload is listed piece by piece, so a file added to the
    repository's telemetry/ must be added to SHIPPED too, or the wheel (and
    every non-clone install) silently goes without it."""
    import subprocess

    try:
        tracked = subprocess.run(
            ["git", "-C", str(REPO), "ls-files", "telemetry"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.split()
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    assert tracked, "git ls-files found nothing under telemetry/; the check would pass vacuously"
    shipped = set(shipped_files(PayloadSource(REPO, "tree")))
    missing = [rel for rel in tracked if _is_shippable(rel) and rel not in shipped]
    assert missing == []


def _is_shippable(rel: str) -> bool:
    # A tracked .gitignore or a personal file is not part of the payload.
    name = Path(rel).name
    return name != ".gitignore" and not is_personal(rel)


def test_package_source_when_payload_dir_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "fabric").mkdir()
    monkeypatch.setattr(payload, "_PACKAGE_PAYLOAD", tmp_path)
    assert payload_source() == PayloadSource(tmp_path, "package")
    assert not is_editable()


def test_fingerprint_changes_when_a_file_changes(tmp_path: Path) -> None:
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.write_text("one")
    b.write_text("two")
    before = fingerprint({"a": a, "b": b})
    assert before == fingerprint({"b": b, "a": a})
    a.write_text("changed")
    assert fingerprint({"a": a, "b": b}) != before
    assert len(file_hash(a)) == 64


def test_hatch_force_include_matches_the_manifest() -> None:
    config = tomllib.loads((REPO / "pyproject.toml").read_text())
    mapping = config["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    expected = {rel: f"fabricgym/_payload/{rel}" for rel in (*SHIPPED, *PACKAGED_ASSETS)}
    assert mapping == expected


@pytest.mark.slow
def test_wheel_contains_the_payload(tmp_path: Path) -> None:
    import subprocess

    out = tmp_path / "dist"
    # Build from the tracked files only: in a clone, setup puts a git-ignored copy of
    # SONiC's files under fabric/, and a directory force-include would carry it.
    export = tmp_path / "export"
    tracked = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "-z"], check=True, capture_output=True, text=True
    ).stdout.split("\0")
    for rel in filter(None, tracked):
        if (REPO / rel).is_file():
            (export / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / rel, export / rel)
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(out), str(export)],
        check=True,
        capture_output=True,
    )
    (wheel,) = out.glob("*.whl")
    with zipfile.ZipFile(wheel) as zf:
        infos = [i for i in zf.infolist() if i.filename.startswith("fabricgym/_payload/")]
    names = [i.filename.removeprefix("fabricgym/_payload/") for i in infos]
    assert any(n.startswith("fabric/profiles/") for n in names)
    assert "config/fabricgym.yaml" in names
    assert not [n for n in names if is_personal(n)]
    with zipfile.ZipFile(wheel) as zf:
        packaged = set(zf.namelist())
    for rel in (
        "fabricgym/sonic/data/profiles/sonic-leaf-bgp.yaml",
        "fabricgym/sonic/data/profiles/sonic-vm-spine-frr.yaml",
        "fabricgym/sonic/data/configs/frr-bgp.conf.tmpl",
        "fabricgym/sonic/data/configs/sonic-rocev2-lossless.md",
    ):
        assert rel in packaged
    # A clone's copy of them under fabric/ (setup puts it there) stays out of the payload.
    assert not [n for n in packaged if n.startswith("fabricgym/_payload/fabric/profiles/sonic")]
    assert "fabricgym/_payload/fabric/configs/frr-bgp.conf.tmpl" not in packaged
    copied = [i for i in infos if not i.filename.startswith("fabricgym/_payload/workloads/")]
    assert sum(i.file_size for i in copied) < 400 * 1024


def test_a_clone_ships_only_what_git_tracks(tmp_path: Path) -> None:
    """A build product under a shipped directory (an ignored build directory)
    or a scratch file must not ship, so the payload and the description built
    from it are the same on every checkout."""
    import subprocess

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q")
    for rel in (
        "telemetry/gnmi-exporter/Dockerfile",
        "telemetry/gnmi-exporter/.gitignore",
        "telemetry/gnmi-exporter/build/out.bin",
        "fabric/profiles/a.yaml",
        "fabric/profiles/scratch.yaml",
    ):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("build/\n" if rel.endswith(".gitignore") else "x")
    git("add", "telemetry/gnmi-exporter", "fabric/profiles/a.yaml")
    names = set(shipped_files(PayloadSource(tmp_path, "tree"), tracked_only=True))
    assert names == {
        "telemetry/gnmi-exporter/Dockerfile",
        "telemetry/gnmi-exporter/.gitignore",  # tracked, so it ships as before
        "fabric/profiles/a.yaml",
    }
    # Setup's walk runs no subprocess, so it sees every file.
    assert "fabric/profiles/scratch.yaml" in shipped_files(PayloadSource(tmp_path, "tree"))


def test_tracked_only_refuses_a_tree_that_is_not_a_clone(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config/fabricgym.yaml").write_text("x")
    with pytest.raises(ValueError, match="not a git work tree"):
        shipped_files(PayloadSource(tmp_path, "tree"), tracked_only=True)


def test_setup_walk_runs_no_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    """The refresh fingerprints the payload on every command: no git there."""
    import subprocess

    def refuse(*a: object, **k: object) -> None:
        raise AssertionError("shipped_files ran a subprocess")

    monkeypatch.setattr(subprocess, "run", refuse)
    assert shipped_files(PayloadSource(REPO, "tree"))
