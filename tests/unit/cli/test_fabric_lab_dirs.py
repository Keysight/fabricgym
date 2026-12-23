"""Lab-dir resolution through the fabric CLI (build/deploy write targets, scoping)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from fabricgym._cli.fabric import fabric_app
from tests.fabric_paths_helpers import pin, pinned_paths
from tests.unit.cli.helpers import REPO_FABRIC, lab_with_spec

runner = CliRunner()


def _tmp_library(tmp_path: Path) -> Path:
    lib = tmp_path / "repo" / "fabric"
    shutil.copytree(
        REPO_FABRIC, lib, ignore=shutil.ignore_patterns("bound", "deployed", "fabric.local.yaml")
    )
    return lib


@pytest.mark.unit
class TestBuildWritesIntoPrimaryHierarchy:
    def test_lab_spec_writes_lab_bound(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        a = lab_with_spec(tmp_path / "lab-a")
        b = tmp_path / "lab-b" / "fabric"
        b.mkdir(parents=True)
        pin(monkeypatch, pinned_paths(REPO_FABRIC, a, b))
        result = runner.invoke(fabric_app, ["build", "lab-p2p"])
        assert result.exit_code == 0, result.output
        assert list((a / "bound").glob("*.yaml")), "bound file must land in lab A"
        assert not (b / "bound").exists()

    def test_library_example_writes_library_bound(self, tmp_path, monkeypatch):
        lib = _tmp_library(tmp_path)
        monkeypatch.chdir(tmp_path / "repo")
        lab = tmp_path / "lab-a" / "fabric"
        lab.mkdir(parents=True)
        pin(monkeypatch, pinned_paths(lib, lab))
        result = runner.invoke(fabric_app, ["build", "fabric/examples/p2p-linux.yaml"])
        assert result.exit_code == 0, result.output
        assert list((lib / "bound").glob("*.yaml"))
        assert not (lab / "bound").exists()

    def test_ambiguous_spec_label_errors_with_tip(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        a = lab_with_spec(tmp_path / "lab-a")
        b = lab_with_spec(tmp_path / "lab-b")
        pin(monkeypatch, pinned_paths(REPO_FABRIC, a, b))
        result = runner.invoke(fabric_app, ["build", "lab-p2p"], env={"COLUMNS": "300"})
        assert result.exit_code == 1
        flat = result.output.replace("\n", "")
        assert "->  lab-a/fabric/specs/lab-p2p" in flat
        assert "->  lab-b/fabric/specs/lab-p2p" in flat

    def test_site_only_in_other_lab_is_cross_hierarchy(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        a = lab_with_spec(tmp_path / "lab-a")
        b = tmp_path / "lab-b" / "fabric"
        (b / "sites").mkdir(parents=True)
        (b / "sites" / "s.yaml").write_text("site: s\nwhere: containerlab\n")
        pin(monkeypatch, pinned_paths(REPO_FABRIC, a, b))
        result = runner.invoke(
            fabric_app, ["build", "lab-p2p", "--site", "s"], env={"COLUMNS": "300"}
        )
        assert result.exit_code == 1
        flat = result.output.replace("\n", "")
        assert "another lab dir" in flat

    def test_outside_path_with_two_labs_needs_lab_dir(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        a = tmp_path / "lab-a" / "fabric"
        b = tmp_path / "lab-b" / "fabric"
        a.mkdir(parents=True)
        b.mkdir(parents=True)
        loose = tmp_path / "loose" / "loose-p2p.yaml"
        loose.parent.mkdir()
        loose.write_text(
            (REPO_FABRIC / "examples" / "p2p-linux.yaml")
            .read_text()
            .replace("fabric: p2p-linux", "fabric: loose-p2p")
        )
        pin(monkeypatch, pinned_paths(REPO_FABRIC, a, b))
        result = runner.invoke(fabric_app, ["build", str(loose)], env={"COLUMNS": "300"})
        assert result.exit_code == 1
        assert "--lab-dir" in result.output
        result = runner.invoke(
            fabric_app, ["build", str(loose), "--lab-dir", str(tmp_path / "lab-b")]
        )
        assert result.exit_code == 0, result.output
        assert list((b / "bound").glob("*.yaml"))

    def test_site_in_lab_and_library_examples_conflicts(self, tmp_path, monkeypatch):
        lib = _tmp_library(tmp_path)
        monkeypatch.chdir(tmp_path / "repo")
        a = lab_with_spec(tmp_path / "lab-a")
        shipped = sorted((lib / "examples" / "sites").glob("*.yaml"))[0]
        (a / "sites").mkdir()
        shutil.copy(shipped, a / "sites" / shipped.name)
        pin(monkeypatch, pinned_paths(lib, a))
        result = runner.invoke(
            fabric_app, ["build", "lab-p2p", "--site", shipped.stem], env={"COLUMNS": "300"}
        )
        assert result.exit_code == 1
        assert "multiple" in result.output
        flat = result.output.replace("\n", "")
        assert str(a / "sites" / shipped.name) in flat
        assert str(lib / "examples" / "sites" / shipped.name) in flat

    def test_lab_dir_naming_other_lab_than_input_errors(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        a = lab_with_spec(tmp_path / "lab-a")
        b = tmp_path / "lab-b" / "fabric"
        b.mkdir(parents=True)
        pin(monkeypatch, pinned_paths(REPO_FABRIC, a, b))
        result = runner.invoke(
            fabric_app,
            ["build", "lab-p2p", "--lab-dir", str(tmp_path / "lab-b")],
            env={"COLUMNS": "300"},
        )
        assert result.exit_code == 1
        assert "conflicts" in result.output
        assert f"lives in {tmp_path / 'lab-a'}, so --lab-dir" in result.output.replace("\n", "")
        assert not (a / "bound").exists()
        assert not (b / "bound").exists()

    def test_lab_dir_matching_input_lab_is_accepted(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        a = lab_with_spec(tmp_path / "lab-a")
        pin(monkeypatch, pinned_paths(REPO_FABRIC, a))
        result = runner.invoke(
            fabric_app, ["build", "lab-p2p", "--lab-dir", str(tmp_path / "lab-a")]
        )
        assert result.exit_code == 0, result.output
        assert list((a / "bound").glob("*.yaml"))

    def test_lab_dir_adopts_library_input_into_that_lab(self, tmp_path, monkeypatch):
        lib = _tmp_library(tmp_path)
        monkeypatch.chdir(tmp_path / "repo")
        a = tmp_path / "lab-a" / "fabric"
        b = tmp_path / "lab-b" / "fabric"
        a.mkdir(parents=True)
        b.mkdir(parents=True)
        pin(monkeypatch, pinned_paths(lib, a, b))
        result = runner.invoke(
            fabric_app,
            ["build", "fabric/examples/p2p-linux.yaml", "--lab-dir", str(tmp_path / "lab-b")],
        )
        assert result.exit_code == 0, result.output
        assert list((b / "bound").glob("*.yaml")), "bound file must land in lab B"
        assert not (a / "bound").exists()
        assert not (lib / "bound").exists()

    def test_lab_dir_and_site_in_different_lab_conflicts(self, tmp_path, monkeypatch):
        lib = _tmp_library(tmp_path)
        monkeypatch.chdir(tmp_path / "repo")
        a = tmp_path / "lab-a" / "fabric"
        b = tmp_path / "lab-b" / "fabric"
        b.mkdir(parents=True)
        (lib / "examples" / "sites" / "example-lab.yaml").unlink()
        TestLibraryPrimaryAdoptsSiteLab._site_copy(
            a, TestLibraryPrimaryAdoptsSiteLab._shipped_site()
        )
        pin(monkeypatch, pinned_paths(lib, a, b))
        result = runner.invoke(
            fabric_app,
            [
                "build",
                "fabric/examples/physical-sonic-frr.yaml",
                "--site",
                "example-lab",
                "--lab-dir",
                str(tmp_path / "lab-b"),
            ],
            env={"COLUMNS": "300"},
        )
        assert result.exit_code == 1
        flat = result.output.replace("\n", "")
        assert f"--lab-dir {tmp_path / 'lab-b'} selects {tmp_path / 'lab-b'}" in flat
        assert f"lives in {tmp_path / 'lab-a'}" in flat
        assert not (b / "bound").exists()


@pytest.mark.unit
class TestLibraryPrimaryAdoptsSiteLab:
    @staticmethod
    def _site_copy(lab_fabric: Path, shipped: Path) -> Path:
        (lab_fabric / "sites").mkdir(parents=True, exist_ok=True)
        dest = lab_fabric / "sites" / shipped.name
        shutil.copy(shipped, dest)
        return dest

    @staticmethod
    def _shipped_site() -> Path:
        return REPO_FABRIC / "examples" / "sites" / "example-lab.yaml"

    def test_site_only_in_lab_a_writes_lab_a_bound(self, tmp_path, monkeypatch):
        lib = _tmp_library(tmp_path)
        monkeypatch.chdir(tmp_path / "repo")
        a = tmp_path / "lab-a" / "fabric"
        b = tmp_path / "lab-b" / "fabric"
        b.mkdir(parents=True)
        # Remove the library's copy so the lab copy is the only one.
        (lib / "examples" / "sites" / "example-lab.yaml").unlink()
        self._site_copy(a, self._shipped_site())
        pin(monkeypatch, pinned_paths(lib, a, b))
        result = runner.invoke(
            fabric_app,
            ["build", "fabric/examples/physical-sonic-frr.yaml", "--site", "example-lab"],
            env={"COLUMNS": "300"},
        )
        assert result.exit_code == 0, result.output
        assert list((a / "bound").glob("*.yaml")), "bound file must land in lab A"
        assert not (b / "bound").exists()
        assert not (lib / "bound").exists()

    def test_site_in_two_labs_conflicts(self, tmp_path, monkeypatch):
        lib = _tmp_library(tmp_path)
        monkeypatch.chdir(tmp_path / "repo")
        a = tmp_path / "lab-a" / "fabric"
        b = tmp_path / "lab-b" / "fabric"
        (lib / "examples" / "sites" / "example-lab.yaml").unlink()
        self._site_copy(a, self._shipped_site())
        self._site_copy(b, self._shipped_site())
        pin(monkeypatch, pinned_paths(lib, a, b))
        result = runner.invoke(
            fabric_app,
            ["build", "fabric/examples/physical-sonic-frr.yaml", "--site", "example-lab"],
            env={"COLUMNS": "300"},
        )
        assert result.exit_code == 1
        assert "lab-a/fabric/sites/example-lab.yaml" in result.output
        assert "lab-b/fabric/sites/example-lab.yaml" in result.output

    def test_site_in_lab_and_library_examples_conflicts_for_library_primary(
        self, tmp_path, monkeypatch
    ):
        lib = _tmp_library(tmp_path)
        monkeypatch.chdir(tmp_path / "repo")
        a = tmp_path / "lab-a" / "fabric"
        shipped = lib / "examples" / "sites" / "example-lab.yaml"
        self._site_copy(a, shipped)
        pin(monkeypatch, pinned_paths(lib, a))
        result = runner.invoke(
            fabric_app,
            ["build", "fabric/examples/physical-sonic-frr.yaml", "--site", "example-lab"],
            env={"COLUMNS": "300"},
        )
        assert result.exit_code == 1
        flat = result.output.replace("\n", "")
        assert str(a / "sites" / "example-lab.yaml") in flat
        assert str(shipped) in flat


def _seed_site_discovered(fabric_dir: Path, site: str) -> Path:
    p = fabric_dir / "sites" / f"{site}.discovered.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("cables: []\nvrf: {}\n")
    return p


@pytest.mark.unit
class TestDiscoverWritesIntoSiteHierarchy:
    def test_rewrite_lands_beside_existing_file(self, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import _write_discovered

        monkeypatch.chdir(tmp_path)
        a = tmp_path / "lab-a" / "fabric"
        b = tmp_path / "lab-b" / "fabric"
        existing = _seed_site_discovered(b, "s")
        paths = pin(monkeypatch, pinned_paths(REPO_FABRIC, a, b))
        _write_discovered(
            "s",
            [],
            {"h1": {"fab0": "vrf1"}},
            apply=True,
            force=False,
            read_dirs=paths.scoped_read_dirs(paths.labs[1]),
            out_dir=b,
        )
        assert existing.read_text() != "cables: []\nvrf: {}\n"
        assert not (a / "sites").exists()

    def test_existing_file_outside_out_dir_is_a_hard_stop(self, tmp_path, monkeypatch, capsys):
        import typer

        from fabricgym._cli.fabric import _write_discovered

        monkeypatch.chdir(tmp_path)
        a = tmp_path / "lab-a" / "fabric"
        b = tmp_path / "lab-b" / "fabric"
        existing = _seed_site_discovered(b, "s")
        paths = pin(monkeypatch, pinned_paths(REPO_FABRIC, a, b))
        with pytest.raises(typer.Exit):
            _write_discovered(
                "s",
                [],
                {"h1": {"fab0": "vrf1"}},
                apply=True,
                force=False,
                read_dirs=paths.scoped_read_dirs(paths.labs[1]),
                out_dir=a,
            )
        assert existing.read_text() == "cables: []\nvrf: {}\n"
        assert not (a / "sites").exists()
        flat = capsys.readouterr().out.replace("\n", "")
        assert str(existing) in flat
        assert "Move it into" in flat

    def test_library_spec_with_site_in_lab_adopts_that_lab(self, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import _adopt_site_hierarchy, _resolve_primary

        lib = _tmp_library(tmp_path)
        monkeypatch.chdir(tmp_path / "repo")
        a = tmp_path / "lab-a" / "fabric"
        b = tmp_path / "lab-b" / "fabric"
        shutil.copy(
            lib / "examples" / "sites" / "example-lab.yaml",
            _mk(a / "sites") / "lab-a-site.yaml",
        )
        b.mkdir(parents=True)
        paths = pin(monkeypatch, pinned_paths(lib, a, b))
        spec_path, h = _resolve_primary(
            "fabric/examples/physical-sonic-frr.yaml", "specs", "spec", lab_dir=None
        )
        assert h.is_library
        h = _adopt_site_hierarchy(
            "lab-a-site", h, library_input=paths.library.contains(spec_path), lab_dir=None
        )
        assert h.fabric_dir == a


@pytest.mark.unit
class TestDiscoverSiteErrorsAreClean:
    """A site that is cross-hierarchy or ambiguous is a clean exit, never a traceback."""

    @staticmethod
    def _assert_clean_exit(result) -> None:
        assert result.exit_code == 1, result.output
        assert result.exception is None or isinstance(result.exception, SystemExit), repr(
            result.exception
        )

    def test_site_only_in_other_lab_exits_cleanly(self, tmp_path, monkeypatch):
        lib = _tmp_library(tmp_path)
        monkeypatch.chdir(tmp_path / "repo")
        a = lab_with_spec(tmp_path / "lab-a")
        b = tmp_path / "lab-b" / "fabric"
        shutil.copy(
            lib / "examples" / "sites" / "example-lab.yaml",
            _mk(b / "sites") / "onlyb.yaml",
        )
        pin(monkeypatch, pinned_paths(lib, a, b))
        result = runner.invoke(
            fabric_app,
            ["discover", "lab-p2p", "--site", "onlyb", "--credentials", "c"],
            env={"COLUMNS": "300"},
        )
        self._assert_clean_exit(result)
        flat = result.output.replace("\n", "")
        assert "site 'onlyb'" in flat
        assert str(b / "sites" / "onlyb.yaml") in flat

    def test_site_in_lab_and_library_examples_exits_cleanly(self, tmp_path, monkeypatch):
        lib = _tmp_library(tmp_path)
        monkeypatch.chdir(tmp_path / "repo")
        a = lab_with_spec(tmp_path / "lab-a")
        shipped = lib / "examples" / "sites" / "example-lab.yaml"
        shutil.copy(shipped, _mk(a / "sites") / shipped.name)
        pin(monkeypatch, pinned_paths(lib, a))
        result = runner.invoke(
            fabric_app,
            ["discover", "lab-p2p", "--site", "example-lab", "--credentials", "c"],
            env={"COLUMNS": "300"},
        )
        self._assert_clean_exit(result)
        flat = result.output.replace("\n", "")
        assert "site 'example-lab'" in flat
        assert str(a / "sites" / shipped.name) in flat
        assert str(shipped) in flat


def _mk(d: Path) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    return d


@pytest.mark.unit
class TestDriftAndCleanupResolveInPrimaryHierarchy:
    def test_credentials_from_other_lab_is_cross_hierarchy(self, tmp_path, monkeypatch):
        import typer

        from fabricgym._cli.fabric import _resolve_in_scope

        monkeypatch.chdir(tmp_path)
        a = tmp_path / "lab-a" / "fabric"
        b = tmp_path / "lab-b" / "fabric"
        (b / "credentials").mkdir(parents=True)
        (b / "credentials" / "c.yaml").write_text("{}\n")
        a.mkdir(parents=True)
        paths = pin(monkeypatch, pinned_paths(REPO_FABRIC, a, b))
        with pytest.raises(typer.Exit):
            _resolve_in_scope("c", "credentials", "credentials", paths.labs[0])

    @pytest.mark.parametrize("typed", ["c", "c.yaml"])
    def test_secondary_name_with_or_without_yaml_resolves(self, typed, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import _resolve_in_scope

        monkeypatch.chdir(tmp_path)
        a = tmp_path / "lab-a" / "fabric"
        (a / "credentials").mkdir(parents=True)
        (a / "credentials" / "c.yaml").write_text("{}\n")
        paths = pin(monkeypatch, pinned_paths(REPO_FABRIC, a))
        got = _resolve_in_scope(typed, "credentials", "credentials", paths.labs[0])
        assert got == a / "credentials" / "c.yaml"

    def test_telemetry_verify_credentials_in_other_lab_exits(self, tmp_path, monkeypatch):
        from fabricgym._cli.telemetry import telemetry_app

        monkeypatch.chdir(tmp_path)
        a = tmp_path / "lab-a" / "fabric"
        b = tmp_path / "lab-b" / "fabric"
        (a / "deployed").mkdir(parents=True)
        (a / "deployed" / "t.yaml").write_text("x: 1\n")
        (b / "credentials").mkdir(parents=True)
        (b / "credentials" / "c.yaml").write_text("{}\n")
        pin(monkeypatch, pinned_paths(REPO_FABRIC, a, b))
        from unittest.mock import patch

        # configure_logging mutates process-global structlog state; keep it out of other tests.
        with (
            patch("fabricgym._utils.logging.configure_logging"),
            patch("fabricgym._cli.telemetry.DeployedTopology") as topo_cls,
        ):
            topo_cls.load_yaml.return_value.credentials = None
            result = runner.invoke(
                telemetry_app,
                ["verify", "-t", "t", "--credentials", "c"],
                env={"COLUMNS": "300"},
            )
        assert result.exit_code == 1
        assert "not in this command's hierarchy" in result.output.replace("\n", " ")


def _two_labs(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    a = tmp_path / "lab-a" / "fabric"
    b = tmp_path / "lab-b" / "fabric"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    paths = pin(monkeypatch, pinned_paths(REPO_FABRIC, a, b))
    return a, b, paths


def _seed_bound(fabric_dir: Path) -> Path:
    from tests.unit.cli.helpers import write_minimal_bound

    (fabric_dir / "bound").mkdir(parents=True, exist_ok=True)
    p = fabric_dir / "bound" / "t.yaml"
    write_minimal_bound(p)
    return p


def _seed_deployed(fabric_dir: Path, platform: str = "containerlab") -> Path:
    from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

    (fabric_dir / "deployed").mkdir(parents=True, exist_ok=True)
    p = fabric_dir / "deployed" / "d.yaml"
    DeployedTopology(
        name="d",
        state=DeploymentState.DEPLOYED,
        platform=platform,
        nodes=[],
        links=[],
        platform_stash={},
    ).save_yaml(p)
    return p


def _seed_credentials(fabric_dir: Path) -> None:
    (fabric_dir / "credentials").mkdir(parents=True, exist_ok=True)
    (fabric_dir / "credentials" / "c.yaml").write_text("{}\n")


@pytest.mark.unit
class TestCrossLabSecondaryInputs:
    @pytest.mark.parametrize(
        "argv",
        [
            ["drift", "-t", "t", "--credentials", "c"],
            ["adopt", "-t", "t", "--credentials", "c"],
            ["cleanup", "-t", "d", "--credentials", "c"],
        ],
        ids=["drift", "adopt", "cleanup"],
    )
    def test_credentials_only_in_other_lab_exit_1(self, argv, tmp_path, monkeypatch):
        a, b, _ = _two_labs(tmp_path, monkeypatch)
        _seed_bound(a)
        _seed_deployed(a)
        _seed_credentials(b)
        result = runner.invoke(fabric_app, argv, env={"COLUMNS": "300"})
        assert result.exit_code == 1, result.output
        assert "not in this command's hierarchy" in result.output.replace("\n", " ")

    def test_drift_deployed_only_in_other_lab_exits_1(self, tmp_path, monkeypatch):
        a, b, _ = _two_labs(tmp_path, monkeypatch)
        from tests.unit.cli.helpers import write_credentials

        _seed_bound(a)
        (a / "credentials").mkdir()
        write_credentials(a / "credentials" / "c.yaml")
        _seed_deployed(b)
        from unittest.mock import patch

        with (
            patch("fabricgym._cli.fabric.build_node_executors", return_value=({}, {})),
            patch(
                "fabricgym._infrastructure.fabric.drift_checker.DriftChecker.verify_desired",
                return_value=[],
            ),
        ):
            result = runner.invoke(
                fabric_app,
                ["drift", "-t", "t", "--credentials", "c", "--desired", "--deployed", "d"],
                env={"COLUMNS": "300"},
            )
        assert result.exit_code == 1, result.output
        assert "not in this command's hierarchy" in result.output.replace("\n", " ")

    def test_cleanup_platform_lookup_is_scoped_to_the_deployed_hierarchy(
        self, tmp_path, monkeypatch
    ):
        from unittest.mock import MagicMock, patch

        a, b, _ = _two_labs(tmp_path, monkeypatch)
        _seed_deployed(a)
        with patch("fabricgym._cli.fabric._load_deployer", return_value=MagicMock()) as load:
            result = runner.invoke(fabric_app, ["cleanup", "-t", "d"])
        assert result.exit_code == 0, result.output
        dirs = list(load.call_args.kwargs["read_dirs"])
        assert a in dirs
        assert b not in dirs

    def test_cleanup_platform_only_in_other_lab_is_not_found(self, tmp_path, monkeypatch):
        a, b, _ = _two_labs(tmp_path, monkeypatch)
        (b / "platforms").mkdir()
        (b / "platforms" / "physical-x.yaml").write_text("{}\n")
        _seed_deployed(a, platform="physical-x")
        result = runner.invoke(fabric_app, ["cleanup", "-t", "d"], env={"COLUMNS": "300"})
        assert result.exit_code == 1, result.output
        assert result.exception is None or isinstance(result.exception, SystemExit), repr(
            result.exception
        )
        flat = result.output.replace("\n", "")
        assert "physical-x" in flat
        assert str(b / "platforms" / "physical-x.yaml") in flat


@pytest.mark.unit
class TestLintResolvesEachFileOnItsOwn:
    def test_file_outside_every_lab_needs_no_lab_dir(self, tmp_path, monkeypatch):
        _two_labs(tmp_path, monkeypatch)
        draft = tmp_path / "draft.yaml"
        draft.write_text("{}\n")
        result = runner.invoke(
            fabric_app, ["lint", "--profile", str(draft)], env={"COLUMNS": "300"}
        )
        assert "--lab-dir" not in result.output
        assert result.exception is None or isinstance(result.exception, SystemExit), repr(
            result.exception
        )
        assert str(draft) in result.output.replace("\n", "")


@pytest.mark.unit
class TestCreationCommandsNeedLabDir:
    def _two_labs(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        a = tmp_path / "lab-a" / "fabric"
        b = tmp_path / "lab-b" / "fabric"
        a.mkdir(parents=True)
        b.mkdir(parents=True)
        pin(monkeypatch, pinned_paths(REPO_FABRIC, a, b))
        return a, b

    def test_init_without_flag_errors(self, tmp_path, monkeypatch):
        self._two_labs(tmp_path, monkeypatch)
        result = runner.invoke(fabric_app, ["init", "f1"])
        assert result.exit_code == 1
        assert "--lab-dir" in result.output

    def test_init_with_flag_writes_there(self, tmp_path, monkeypatch):
        _a, b = self._two_labs(tmp_path, monkeypatch)
        result = runner.invoke(fabric_app, ["init", "f1", "--lab-dir", str(tmp_path / "lab-b")])
        assert result.exit_code == 0, result.output
        assert (b / "specs" / "f1.yaml").is_file()

    def test_init_site_with_flag(self, tmp_path, monkeypatch):
        _a, b = self._two_labs(tmp_path, monkeypatch)
        result = runner.invoke(
            fabric_app, ["init", "s1", "--site", "--lab-dir", str(tmp_path / "lab-b")]
        )
        assert result.exit_code == 0, result.output
        assert (b / "sites" / "s1.yaml").is_file()

    def test_lab_dir_with_trailing_fabric_rejected(self, tmp_path, monkeypatch):
        self._two_labs(tmp_path, monkeypatch)
        result = runner.invoke(
            fabric_app, ["init", "f1", "--lab-dir", str(tmp_path / "lab-b" / "fabric")]
        )
        assert result.exit_code == 1
        assert "drop the trailing /fabric" in result.output

    def test_import_directory_and_lab_dir_exclusive(self, tmp_path, monkeypatch):
        self._two_labs(tmp_path, monkeypatch)
        src = tmp_path / "x.clab.yml"
        src.write_text("name: x\n")
        result = runner.invoke(
            fabric_app,
            ["import", str(src), "--directory", str(tmp_path / "o"), "--lab-dir", str(tmp_path)],
        )
        assert result.exit_code == 1
        assert "mutually exclusive" in result.output


@pytest.mark.unit
def test_old_cli_helpers_are_gone() -> None:
    import fabricgym._cli.fabric as f

    for name in ("_fabric_write_dir", "_fabric_read_dirs", "_resolve_file"):
        assert not hasattr(f, name), name


@pytest.mark.unit
class TestSpecResolutionErrorsAreClean:
    """A building block the spec or site names that does not resolve is a clean exit."""

    @staticmethod
    def _assert_clean_exit(result) -> None:
        assert result.exit_code == 1, result.output
        assert result.exception is None or isinstance(result.exception, SystemExit), repr(
            result.exception
        )

    def test_build_site_platform_only_in_other_lab(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        a = lab_with_spec(tmp_path / "lab-a")
        (a / "sites").mkdir()
        (a / "sites" / "s.yaml").write_text("site: s\nwhere: physical-lab-b\n")
        b = tmp_path / "lab-b" / "fabric"
        (b / "platforms").mkdir(parents=True)
        (b / "platforms" / "physical-lab-b.yaml").write_text("{}\n")
        pin(monkeypatch, pinned_paths(REPO_FABRIC, a, b))
        result = runner.invoke(
            fabric_app, ["build", "lab-p2p", "--site", "s"], env={"COLUMNS": "300"}
        )
        self._assert_clean_exit(result)
        flat = result.output.replace("\n", "")
        assert "platforms 'physical-lab-b' is not in this command's hierarchy" in flat
        assert str(b / "platforms" / "physical-lab-b.yaml") in flat
        assert not (a / "bound").exists()

    def test_build_site_platform_missing(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        a = lab_with_spec(tmp_path / "lab-a")
        (a / "sites").mkdir()
        (a / "sites" / "s.yaml").write_text("site: s\nwhere: physical-nowhere\n")
        pin(monkeypatch, pinned_paths(REPO_FABRIC, a))
        result = runner.invoke(
            fabric_app, ["build", "lab-p2p", "--site", "s"], env={"COLUMNS": "300"}
        )
        self._assert_clean_exit(result)
        assert "platforms 'physical-nowhere' not found" in result.output.replace("\n", "")

    def test_discover_role_profile_only_in_other_lab(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        a = tmp_path / "lab-a" / "fabric"
        b = tmp_path / "lab-b" / "fabric"
        _mk(a / "specs").joinpath("phys.yaml").write_text(
            "fabric: phys\ntopology: clos\nsize: {spines: 2, leaves: 2, hosts_per_leaf: 0}\n"
            "roles:\n  leaf: { profile: lab-b-leaf }\n"
        )
        _mk(a / "sites").joinpath("lab.yaml").write_text(
            "site: lab\nwhere: physical\ninventory:\n"
            "  spines: [spine-a.example.com, spine-b.example.com]\n"
            "  leaves: [leaf-a.example.com, leaf-b.example.com]\n"
            "  credentials: lab\n"
        )
        _mk(a / "credentials").joinpath("lab.yaml").write_text(
            "file_kind: credentials\ncredentials:\n  lab: {method: ssh_agent, username: admin}\n"
        )
        shutil.copy(
            REPO_FABRIC / "profiles" / "sonic-leaf-frr.yaml",
            _mk(b / "profiles") / "lab-b-leaf.yaml",
        )
        pin(monkeypatch, pinned_paths(REPO_FABRIC, a, b))
        monkeypatch.setattr("fabricgym._cli.fabric.discover_for_inventory", lambda inv, store: [])
        result = runner.invoke(
            fabric_app,
            ["discover", "phys", "--site", "lab", "--credentials", "lab"],
            env={"COLUMNS": "300"},
        )
        self._assert_clean_exit(result)
        flat = result.output.replace("\n", "")
        assert "profiles 'lab-b-leaf' is not in this command's hierarchy" in flat
        assert not (a / "sites" / "lab.discovered.yaml").exists()


@pytest.mark.unit
class TestSitePathStaysInTheCommandsHierarchy:
    """A lab primary's --site given as a path must not reach into another lab dir."""

    @staticmethod
    def _labs(tmp_path, monkeypatch, library: Path = REPO_FABRIC):
        a = lab_with_spec(tmp_path / "lab-a")
        b = tmp_path / "lab-b" / "fabric"
        _mk(b / "sites").joinpath("s.yaml").write_text("site: s\nwhere: containerlab\n")
        pin(monkeypatch, pinned_paths(library, a, b))
        return a, b

    def test_build_site_path_in_other_lab_is_cross_hierarchy(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        a, b = self._labs(tmp_path, monkeypatch)
        site = b / "sites" / "s.yaml"
        result = runner.invoke(
            fabric_app, ["build", "lab-p2p", "--site", str(site)], env={"COLUMNS": "300"}
        )
        assert result.exit_code == 1, result.output
        assert result.exception is None or isinstance(result.exception, SystemExit), repr(
            result.exception
        )
        flat = result.output.replace("\n", "")
        assert f"lives in {tmp_path / 'lab-b'}" in flat
        assert f"hierarchy is {tmp_path / 'lab-a'}" in flat
        assert not (a / "bound").exists()

    def test_discover_site_path_in_other_lab_is_cross_hierarchy(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _a, b = self._labs(tmp_path, monkeypatch)
        result = runner.invoke(
            fabric_app,
            ["discover", "lab-p2p", "--site", str(b / "sites" / "s.yaml"), "--credentials", "c"],
            env={"COLUMNS": "300"},
        )
        assert result.exit_code == 1, result.output
        assert result.exception is None or isinstance(result.exception, SystemExit), repr(
            result.exception
        )
        assert f"lives in {tmp_path / 'lab-b'}" in result.output.replace("\n", "")

    def test_site_path_in_same_lab_is_allowed(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        a, _b = self._labs(tmp_path, monkeypatch)
        _mk(a / "sites").joinpath("s.yaml").write_text("site: s\nwhere: containerlab\n")
        result = runner.invoke(
            fabric_app, ["build", "lab-p2p", "--site", str(a / "sites" / "s.yaml")]
        )
        assert result.exit_code == 0, result.output
        assert (a / "bound" / "lab-p2p@s.yaml").is_file()

    def test_site_path_outside_every_lab_is_allowed(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        a, _b = self._labs(tmp_path, monkeypatch)
        loose = _mk(tmp_path / "loose") / "s.yaml"
        loose.write_text("site: s\nwhere: containerlab\n")
        result = runner.invoke(fabric_app, ["build", "lab-p2p", "--site", str(loose)])
        assert result.exit_code == 0, result.output
        assert (a / "bound" / "lab-p2p@s.yaml").is_file()

    def test_site_path_in_library_is_allowed(self, tmp_path, monkeypatch):
        lib = _tmp_library(tmp_path)
        monkeypatch.chdir(tmp_path / "repo")
        a, _b = self._labs(tmp_path, monkeypatch, library=lib)
        _mk(lib / "sites").joinpath("s.yaml").write_text("site: s\nwhere: containerlab\n")
        result = runner.invoke(
            fabric_app, ["build", "lab-p2p", "--site", str(lib / "sites" / "s.yaml")]
        )
        assert result.exit_code == 0, result.output
        assert (a / "bound" / "lab-p2p@s.yaml").is_file()


@pytest.mark.unit
class TestInvalidSpecIsACleanError:
    """A spec the resolver rejects (here: `fabric:` differs from the file stem) exits 1."""

    @staticmethod
    def _lab(tmp_path, monkeypatch) -> Path:
        monkeypatch.chdir(tmp_path)
        a = lab_with_spec(tmp_path / "lab-a")
        text = (a / "specs" / "lab-p2p.yaml").read_text()
        (a / "specs" / "renamed.yaml").write_text(text)
        pin(monkeypatch, pinned_paths(REPO_FABRIC, a))
        return a

    def test_build(self, tmp_path, monkeypatch):
        a = self._lab(tmp_path, monkeypatch)
        result = runner.invoke(fabric_app, ["build", "renamed"], env={"COLUMNS": "300"})
        TestSpecResolutionErrorsAreClean._assert_clean_exit(result)
        assert "must match file stem" in result.output.replace("\n", " ")
        assert not (a / "bound").exists()

    def test_discover(self, tmp_path, monkeypatch):
        self._lab(tmp_path, monkeypatch)
        result = runner.invoke(
            fabric_app,
            ["discover", "renamed", "--credentials", "c"],
            env={"COLUMNS": "300"},
        )
        TestSpecResolutionErrorsAreClean._assert_clean_exit(result)
        assert "must match file stem" in result.output.replace("\n", " ")


@pytest.mark.unit
def test_discover_chassis_role_profile_only_in_other_lab(tmp_path, monkeypatch):
    """The chassis branch resolves its switch-only inventory under the same clean-exit rule."""
    monkeypatch.chdir(tmp_path)
    a = tmp_path / "lab-a" / "fabric"
    b = tmp_path / "lab-b" / "fabric"
    _mk(a / "specs").joinpath("ares.yaml").write_text(
        "fabric: ares\ntopology: clos\nsize: {spines: 2, leaves: 2, hosts_per_leaf: 4}\n"
        "roles:\n  leaf: { profile: lab-b-leaf }\n"
    )
    _mk(a / "sites").joinpath("lab.yaml").write_text(
        "site: lab\nwhere: physical-l2\ninventory:\n"
        "  spines: [spine-a.example.com, spine-b.example.com]\n"
        "  leaves: [leaf-a.example.com, leaf-b.example.com]\n"
        "  credentials: lab\n"
        "  chassis: {kind: keysight-aresone, host: chassis1.example.com, credentials: lab}\n"
    )
    _mk(a / "credentials").joinpath("lab.yaml").write_text(
        "file_kind: credentials\ncredentials:\n  lab: {method: ssh_agent, username: admin}\n"
    )
    shutil.copy(
        REPO_FABRIC / "profiles" / "sonic-leaf-frr.yaml", _mk(b / "profiles") / "lab-b-leaf.yaml"
    )
    pin(monkeypatch, pinned_paths(REPO_FABRIC, a, b))
    result = runner.invoke(
        fabric_app,
        ["discover", "ares", "--site", "lab", "--credentials", "lab"],
        env={"COLUMNS": "300"},
    )
    TestSpecResolutionErrorsAreClean._assert_clean_exit(result)
    assert "profiles 'lab-b-leaf' is not in this command's hierarchy" in result.output.replace(
        "\n", ""
    )
    assert not (a / "sites" / "lab.discovered.yaml").exists()


@pytest.mark.unit
class TestLabPlatformFiles:
    def test_platform_without_role_defaults_fails_build_with_the_fix(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        a = lab_with_spec(tmp_path / "lab-a")
        (a / "platforms").mkdir()
        (a / "platforms" / "lab-variant.yaml").write_text(
            "file_kind: platform\n"
            "name: lab-variant\n"
            "addressing: {source: adopt}\n"
            "kind_mappings:\n  linux: {config_method: ssh, telemetry: none}\n"
        )
        (a / "sites").mkdir()
        (a / "sites" / "s.yaml").write_text("site: s\nwhere: lab-variant\n")
        pin(monkeypatch, pinned_paths(REPO_FABRIC, a))
        result = runner.invoke(
            fabric_app, ["build", "lab-p2p", "--site", "s"], env={"COLUMNS": "300"}
        )
        assert result.exit_code == 1
        flat = result.output.replace("\n", " ")
        assert "lab-variant.yaml is invalid" in flat
        assert "has no role_defaults: block" in flat
        assert "fabricgym fabric list platforms" in flat

    def test_platform_with_role_defaults_builds(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        a = lab_with_spec(tmp_path / "lab-a")
        (a / "platforms").mkdir()
        text = (REPO_FABRIC / "platforms" / "containerlab.yaml").read_text()
        (a / "platforms" / "lab-variant.yaml").write_text(
            text.replace("name: containerlab", "name: lab-variant\ndeployer: containerlab")
        )
        (a / "sites").mkdir()
        (a / "sites" / "s.yaml").write_text("site: s\nwhere: lab-variant\n")
        pin(monkeypatch, pinned_paths(REPO_FABRIC, a))
        result = runner.invoke(fabric_app, ["build", "lab-p2p", "--site", "s"])
        assert result.exit_code == 0, result.output

    def test_platform_naming_no_known_deployer_fails_build(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        a = lab_with_spec(tmp_path / "lab-a")
        (a / "platforms").mkdir()
        text = (REPO_FABRIC / "platforms" / "containerlab.yaml").read_text()
        (a / "platforms" / "lab-variant.yaml").write_text(
            text.replace("name: containerlab", "name: lab-variant").replace(
                "deployer: containerlab\n", ""
            )
        )
        (a / "sites").mkdir()
        (a / "sites" / "s.yaml").write_text("site: s\nwhere: lab-variant\n")
        pin(monkeypatch, pinned_paths(REPO_FABRIC, a))
        result = runner.invoke(
            fabric_app, ["build", "lab-p2p", "--site", "s"], env={"COLUMNS": "300"}
        )
        assert result.exit_code == 1
        flat = result.output.replace("\n", " ")
        assert "'lab-variant' names no deployer" in flat
        assert "Set `deployer:` in platforms/lab-variant.yaml" in flat
