from __future__ import annotations

import os
from pathlib import Path

import pytest

from fabricgym._config.fabric_paths import (
    CONFIG_FILENAME,
    FabricLabelAmbiguous,
    FabricNameConflict,
    FabricNameCrossHierarchy,
    FabricNameNotFound,
    FabricPaths,
    FabricPathsError,
    Hierarchy,
    LabDirError,
    load_fabric_paths,
    resolve_label,
    resolve_named,
)


def _lab(root: Path) -> Path:
    (root / "fabric").mkdir(parents=True)
    return root


def _config(cwd: Path, body: str) -> None:
    (cwd / "fabric").mkdir(parents=True, exist_ok=True)
    (cwd / CONFIG_FILENAME).parent.mkdir(parents=True, exist_ok=True)
    (cwd / CONFIG_FILENAME).write_text(body)


@pytest.mark.unit
class TestDefaults:
    def test_no_config_is_library_only(self, tmp_path: Path) -> None:
        paths = load_fabric_paths(cwd=tmp_path)
        assert paths.library == Hierarchy(tmp_path / "fabric", is_library=True)
        assert paths.labs == ()

    def test_empty_lab_dirs_is_library_only(self, tmp_path: Path) -> None:
        _config(tmp_path, "lab_dirs: []\n")
        assert load_fabric_paths(cwd=tmp_path).labs == ()


@pytest.mark.unit
class TestWorkspace:
    """With no explicit location the workspace of the installation is read, not the cwd."""

    def _workspace(self) -> Path:
        from fabricgym import installation

        return installation.current().workspace

    def test_config_file_is_config_labs_yaml(self) -> None:
        assert CONFIG_FILENAME == "config/labs.yaml"

    def test_library_is_the_workspace_fabric_dir(self, tmp_path: Path, monkeypatch) -> None:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        ws = self._workspace()
        assert load_fabric_paths().library == Hierarchy(ws / "fabric", is_library=True)

    def test_lab_dirs_read_from_config_labs_yaml(self, tmp_path: Path, monkeypatch) -> None:
        ws = self._workspace()
        lab = _lab(tmp_path / "lab-a")
        (ws / CONFIG_FILENAME).write_text(f"lab_dirs:\n  - {lab}\n")
        monkeypatch.chdir(tmp_path)
        assert [h.root for h in load_fabric_paths().labs] == [lab]

    def test_relative_lab_dirs_resolve_against_the_workspace(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        ws = self._workspace()
        sibling = _lab(ws.parent / "lab-rel")
        (ws / CONFIG_FILENAME).write_text("lab_dirs:\n  - ../lab-rel\n")
        monkeypatch.chdir(tmp_path)
        assert [h.root for h in load_fabric_paths().labs] == [sibling]

    def test_explicit_cwd_needs_no_installation(self, tmp_path: Path) -> None:
        lab = _lab(tmp_path / "lab-a")
        _config(tmp_path / "repo", f"lab_dirs:\n  - {lab}\n")
        paths = load_fabric_paths(cwd=tmp_path / "repo")
        assert [h.root for h in paths.labs] == [lab]

    @pytest.mark.no_installation
    def test_explicit_cwd_works_with_no_installation(self, tmp_path: Path) -> None:
        assert load_fabric_paths(cwd=tmp_path).library.fabric_dir == tmp_path / "fabric"

    @pytest.mark.no_installation
    def test_no_installation_raises(self) -> None:
        from fabricgym import installation

        with pytest.raises(installation.NoInstallationError):
            load_fabric_paths()

    def test_old_path_is_not_read(self, tmp_path: Path) -> None:
        lab = _lab(tmp_path / "lab-a")
        _config(tmp_path, f"lab_dirs:\n  - {lab}\n")
        (tmp_path / CONFIG_FILENAME).unlink()
        (tmp_path / "fabric" / "fabric.local.yaml").write_text(f"lab_dirs:\n  - {lab}\n")
        assert load_fabric_paths(cwd=tmp_path).labs == ()
        ws = self._workspace()
        (ws / "fabric" / "fabric.local.yaml").write_text(f"lab_dirs:\n  - {lab}\n")
        assert load_fabric_paths().labs == ()


@pytest.mark.unit
class TestExplicitRoot:
    def test_an_explicit_cwd_wins_over_the_workspace(self, tmp_path: Path) -> None:
        from fabricgym._config.installation.api import current

        lab = _lab(tmp_path / "lab-a")
        (current().workspace / CONFIG_FILENAME).write_text(f"lab_dirs:\n  - {lab}\n")
        paths = load_fabric_paths(cwd=tmp_path)
        assert paths.library.fabric_dir == tmp_path / "fabric"
        assert paths.labs == ()


@pytest.mark.unit
class TestLabDirs:
    def test_roots_with_fabric_child(self, tmp_path: Path) -> None:
        repo = tmp_path / "fabricgym"
        a = _lab(tmp_path / "lab-a")
        b = _lab(tmp_path / "lab-b")
        _config(repo, f"lab_dirs:\n  - {a}\n  - {b}\n")
        paths = load_fabric_paths(cwd=repo)
        assert [h.fabric_dir for h in paths.labs] == [a / "fabric", b / "fabric"]
        assert [h.root for h in paths.labs] == [a, b]

    def test_relative_and_tilde_entries(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        repo = tmp_path / "fabricgym"
        _lab(tmp_path / "home" / "lab-h")
        _lab(tmp_path / "lab-r")
        _config(repo, "lab_dirs:\n  - ~/lab-h\n  - ../lab-r\n")
        roots = [h.root for h in load_fabric_paths(cwd=repo).labs]
        assert roots[0] == tmp_path / "home" / "lab-h"
        assert os.path.abspath(roots[1]) == str(tmp_path / "lab-r")

    def test_missing_fabric_child(self, tmp_path: Path) -> None:
        repo = tmp_path / "fabricgym"
        bare = tmp_path / "lab-x"
        bare.mkdir()
        _config(repo, f"lab_dirs:\n  - {bare}\n")
        with pytest.raises(FabricPathsError, match="has no fabric/ subdirectory"):
            load_fabric_paths(cwd=repo)

    def test_trailing_fabric_gets_tip(self, tmp_path: Path) -> None:
        repo = tmp_path / "fabricgym"
        a = _lab(tmp_path / "lab-a")
        _config(repo, f"lab_dirs:\n  - {a / 'fabric'}\n")
        with pytest.raises(FabricPathsError, match="drop the trailing /fabric") as exc:
            load_fabric_paths(cwd=repo)
        assert str(exc.value).endswith(f"drop the trailing /fabric: {a}")

    def test_not_a_list(self, tmp_path: Path) -> None:
        _config(tmp_path, "lab_dirs: /x\n")
        with pytest.raises(FabricPathsError, match="must be a list"):
            load_fabric_paths(cwd=tmp_path)

    def test_unknown_key(self, tmp_path: Path) -> None:
        _config(tmp_path, "lab_dir: []\n")
        with pytest.raises(FabricPathsError, match="unknown key 'lab_dir'"):
            load_fabric_paths(cwd=tmp_path)

    def test_malformed_yaml(self, tmp_path: Path) -> None:
        _config(tmp_path, "lab_dirs: [unterminated\n")
        with pytest.raises(FabricPathsError, match="invalid YAML"):
            load_fabric_paths(cwd=tmp_path)

    def test_top_level_must_be_mapping(self, tmp_path: Path) -> None:
        _config(tmp_path, "- just\n- a\n- list\n")
        with pytest.raises(FabricPathsError, match="mapping"):
            load_fabric_paths(cwd=tmp_path)

    def test_entries_must_be_strings(self, tmp_path: Path) -> None:
        _config(tmp_path, "lab_dirs:\n  - 42\n")
        with pytest.raises(FabricPathsError, match="lab_dirs"):
            load_fabric_paths(cwd=tmp_path)


@pytest.mark.unit
class TestNesting:
    def test_lab_inside_lab(self, tmp_path: Path) -> None:
        repo = tmp_path / "fabricgym"
        outer = _lab(tmp_path / "outer")
        inner = _lab(outer / "inner")
        _config(repo, f"lab_dirs:\n  - {outer}\n  - {inner}\n")
        with pytest.raises(FabricPathsError, match="nested"):
            load_fabric_paths(cwd=repo)

    def test_lab_is_the_fabricgym_repo(self, tmp_path: Path) -> None:
        repo = tmp_path / "fabricgym"
        _config(repo, f"lab_dirs:\n  - {repo}\n")
        with pytest.raises(FabricPathsError, match="nested"):
            load_fabric_paths(cwd=repo)

    def test_listed_twice(self, tmp_path: Path) -> None:
        repo = tmp_path / "fabricgym"
        a = _lab(tmp_path / "lab-a")
        _config(repo, f"lab_dirs:\n  - {a}\n  - {a}/\n")
        with pytest.raises(FabricPathsError, match="listed twice"):
            load_fabric_paths(cwd=repo)


@pytest.mark.unit
class TestMigrationError:
    def test_old_keys_print_rewritten_block(self, tmp_path: Path) -> None:
        repo = tmp_path / "fabricgym"
        _config(
            repo,
            "write_path: ~/labs/lab-a-fabricgym/fabric\n"
            "read_paths:\n"
            "  - ~/labs/lab-b-fabricgym/fabric\n"
            "  - ~/labs/lab-a-fabricgym/fabric\n"
            "  - ./fabric\n",
        )
        with pytest.raises(FabricPathsError) as exc:
            load_fabric_paths(cwd=repo)
        msg = str(exc.value)
        assert "replaced by 'lab_dirs'" in msg
        assert "lab_dirs:\n  - ~/labs/lab-a-fabricgym\n  - ~/labs/lab-b-fabricgym\n" in msg
        assert "./fabric" not in msg.split("lab_dirs:")[1]


@pytest.mark.unit
class TestHierarchyContainment:
    def test_contains_without_resolving_symlinks(self, tmp_path: Path) -> None:
        real = tmp_path / "real" / "examples"
        real.mkdir(parents=True)
        (real / "x.yaml").write_text("{}")
        sandbox_fabric = tmp_path / "sandbox" / "fabric"
        sandbox_fabric.mkdir(parents=True)
        (sandbox_fabric / "examples").symlink_to(real)
        lib = Hierarchy(sandbox_fabric, is_library=True)
        assert lib.contains(sandbox_fabric / "examples" / "x.yaml")

    def test_hierarchy_of(self, tmp_path: Path) -> None:
        lib = Hierarchy(tmp_path / "repo" / "fabric", is_library=True)
        lab = Hierarchy(tmp_path / "lab-a" / "fabric")
        paths = FabricPaths(library=lib, labs=(lab,))
        assert paths.hierarchy_of(tmp_path / "lab-a" / "fabric" / "bound" / "x.yaml") == lab
        assert paths.hierarchy_of(tmp_path / "repo" / "fabric" / "examples" / "y.yaml") == lib
        assert paths.hierarchy_of(tmp_path / "elsewhere.yaml") is None


@pytest.mark.unit
class TestResolveOutputUsesHierarchy:
    def test_bare_label_lands_in_given_library(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from fabricgym._cli.fabric import _resolve_output
        from fabricgym._config.fabric_paths import load_fabric_paths

        h = load_fabric_paths(cwd=tmp_path).library
        result = _resolve_output("my-topo", "bound", h)
        assert result == tmp_path / "fabric" / "bound" / "my-topo.yaml"

    def test_bare_label_lands_in_given_lab(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = tmp_path / "repo"
        lab = _lab(tmp_path / "lab-a")
        _config(repo, f"lab_dirs:\n  - {lab}\n")
        from fabricgym._cli.fabric import _resolve_output
        from fabricgym._config.fabric_paths import load_fabric_paths

        h = load_fabric_paths(cwd=repo).labs[0]
        result = _resolve_output("my-topo", "bound", h)
        assert result == lab / "fabric" / "bound" / "my-topo.yaml"

    def test_other_labs_do_not_affect_writes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = tmp_path / "repo"
        first = _lab(tmp_path / "lab-a")
        second = _lab(tmp_path / "lab-b")
        _config(repo, f"lab_dirs:\n  - {first}\n  - {second}\n")
        from fabricgym._cli.fabric import _resolve_output
        from fabricgym._config.fabric_paths import load_fabric_paths

        h = next(x for x in load_fabric_paths(cwd=repo).labs if x.root == second)
        result = _resolve_output("my-topo", "bound", h)
        assert result == second / "fabric" / "bound" / "my-topo.yaml"


@pytest.mark.unit
def test_transitional_properties_are_gone() -> None:
    assert not hasattr(FabricPaths, "write_path")
    assert not hasattr(FabricPaths, "read_paths")


@pytest.mark.unit
class TestResolveNamed:
    def _mk(self, root: Path, kind: str, name: str, suffix: str = ".yaml") -> Path:
        d = root / kind
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{name}{suffix}"
        f.write_text("name: x\n")
        return f

    def test_unique_match_resolves(self, tmp_path: Path) -> None:
        from fabricgym._config.fabric_paths import resolve_named

        a, b = tmp_path / "a", tmp_path / "b"
        want = self._mk(b, "profiles", "sonic-leaf-frr")
        got = resolve_named("profiles", "sonic-leaf-frr", [a, b])
        assert got == want

    def test_first_root_does_not_shadow_second(self, tmp_path: Path) -> None:
        # Same name in two roots is a conflict, NOT first-wins.
        from fabricgym._config.fabric_paths import FabricNameConflict, resolve_named

        a, b = tmp_path / "a", tmp_path / "b"
        self._mk(a, "profiles", "dup")
        self._mk(b, "profiles", "dup")
        with pytest.raises(FabricNameConflict, match="dup"):
            resolve_named("profiles", "dup", [a, b])

    def test_absent_name_raises_not_found(self, tmp_path: Path) -> None:
        from fabricgym._config.fabric_paths import FabricNameNotFound, resolve_named

        with pytest.raises(FabricNameNotFound, match="missing"):
            resolve_named("profiles", "missing", [tmp_path / "a"])

    def test_suffix_for_config_templates(self, tmp_path: Path) -> None:
        from fabricgym._config.fabric_paths import resolve_named

        want = self._mk(tmp_path, "configs", "frr-bgp", suffix=".conf.tmpl")
        got = resolve_named("configs", "frr-bgp", [tmp_path], suffix=".conf.tmpl")
        assert got == want


def _write(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}\n")
    return path


@pytest.mark.unit
class TestScopedResolution:
    def _paths(self, tmp_path: Path) -> FabricPaths:
        return FabricPaths(
            library=Hierarchy(tmp_path / "repo" / "fabric", is_library=True),
            labs=(Hierarchy(tmp_path / "a" / "fabric"), Hierarchy(tmp_path / "b" / "fabric")),
        )

    def test_lab_scope_is_lab_then_library(self, tmp_path: Path) -> None:
        paths = self._paths(tmp_path)
        scope = paths.scoped_read_dirs(paths.labs[0])
        assert list(scope) == [tmp_path / "a" / "fabric", tmp_path / "repo" / "fabric"]
        assert scope.elsewhere == (tmp_path / "b" / "fabric",)

    def test_library_scope_is_library_only(self, tmp_path: Path) -> None:
        paths = self._paths(tmp_path)
        scope = paths.scoped_read_dirs(paths.library)
        assert list(scope) == [tmp_path / "repo" / "fabric"]
        assert set(scope.elsewhere) == {tmp_path / "a" / "fabric", tmp_path / "b" / "fabric"}

    def test_found_only_in_other_lab_names_both(self, tmp_path: Path) -> None:
        paths = self._paths(tmp_path)
        _write(tmp_path / "b" / "fabric" / "profiles" / "p.yaml")
        scope = paths.scoped_read_dirs(paths.labs[0])
        with pytest.raises(FabricNameCrossHierarchy) as exc:
            resolve_named("profiles", "p", scope)
        msg = str(exc.value)
        assert str(tmp_path / "a" / "fabric") in msg
        assert str(tmp_path / "b" / "fabric" / "profiles" / "p.yaml") in msg

    def test_cross_hierarchy_is_a_not_found(self, tmp_path: Path) -> None:
        assert issubclass(FabricNameCrossHierarchy, FabricNameNotFound)

    def test_lab_vs_library_collision_is_conflict(self, tmp_path: Path) -> None:
        paths = self._paths(tmp_path)
        _write(tmp_path / "a" / "fabric" / "profiles" / "p.yaml")
        _write(tmp_path / "repo" / "fabric" / "profiles" / "p.yaml")
        with pytest.raises(FabricNameConflict):
            resolve_named("profiles", "p", paths.scoped_read_dirs(paths.labs[0]))

    def test_plain_list_keeps_old_not_found(self, tmp_path: Path) -> None:
        with pytest.raises(FabricNameNotFound) as exc:
            resolve_named("profiles", "p", [tmp_path])
        assert not isinstance(exc.value, FabricNameCrossHierarchy)

    def test_config_template_keeps_scope(self, tmp_path: Path) -> None:
        from fabricgym._domain.fabric.config_template import ConfigTemplate

        paths = self._paths(tmp_path)
        _write(tmp_path / "b" / "fabric" / "configs" / "t.conf.tmpl")
        with pytest.raises(FabricNameCrossHierarchy):
            ConfigTemplate.load_by_name("t", paths.scoped_read_dirs(paths.labs[0]))


@pytest.mark.unit
class TestResolveLabel:
    def _paths(self, tmp_path: Path) -> FabricPaths:
        return FabricPaths(
            library=Hierarchy(tmp_path / "repo" / "fabric", is_library=True),
            labs=(
                Hierarchy(tmp_path / "lab-a-fabricgym" / "fabric"),
                Hierarchy(tmp_path / "lab-b-fabricgym" / "fabric"),
            ),
        )

    def test_bare_label_unique(self, tmp_path: Path) -> None:
        f = _write(tmp_path / "lab-a-fabricgym" / "fabric" / "bound" / "x.yaml")
        assert resolve_label(self._paths(tmp_path), "x", "bound") == f

    def test_label_with_extension_and_components(self, tmp_path: Path) -> None:
        f = _write(tmp_path / "lab-a-fabricgym" / "fabric" / "bound" / "x.yaml")
        paths = self._paths(tmp_path)
        for value in ("x.yaml", "bound/x", "fabric/bound/x.yaml", "lab-a-fabricgym/fabric/bound/x"):
            assert resolve_label(paths, value, "bound") == f, value

    def test_ambiguous_across_labs_with_tips(self, tmp_path: Path) -> None:
        a = _write(tmp_path / "lab-a-fabricgym" / "fabric" / "bound" / "x.yaml")
        b = _write(tmp_path / "lab-b-fabricgym" / "fabric" / "bound" / "x.yaml")
        with pytest.raises(FabricLabelAmbiguous) as exc:
            resolve_label(self._paths(tmp_path), "x", "bound")
        assert set(exc.value.matches) == {a, b}
        assert sorted(exc.value.tips) == [
            "lab-a-fabricgym/fabric/bound/x",
            "lab-b-fabricgym/fabric/bound/x",
        ]
        assert "give more of the path" in str(exc.value)

    def test_lab_vs_library_is_ambiguous(self, tmp_path: Path) -> None:
        _write(tmp_path / "lab-a-fabricgym" / "fabric" / "specs" / "clos.yaml")
        _write(tmp_path / "repo" / "fabric" / "specs" / "clos.yaml")
        with pytest.raises(FabricLabelAmbiguous):
            resolve_label(self._paths(tmp_path), "clos", "specs")

    def test_extra_dirs_take_part(self, tmp_path: Path) -> None:
        ex = _write(tmp_path / "repo" / "fabric" / "examples" / "p2p.yaml")
        paths = self._paths(tmp_path)
        assert (
            resolve_label(
                paths, "p2p", "specs", extra_dirs=[tmp_path / "repo" / "fabric" / "examples"]
            )
            == ex
        )

    def test_exact_path_skips_search(self, tmp_path: Path) -> None:
        f = _write(tmp_path / "loose" / "x.yaml")
        _write(tmp_path / "lab-a-fabricgym" / "fabric" / "bound" / "x.yaml")
        assert resolve_label(self._paths(tmp_path), str(f), "bound") == f

    def test_not_found_lists_searched(self, tmp_path: Path) -> None:
        extra = tmp_path / "extra" / "examples"
        extra.mkdir(parents=True)
        with pytest.raises(FabricNameNotFound) as exc:
            resolve_label(self._paths(tmp_path), "nope", "bound", extra_dirs=[extra])
        msg = str(exc.value)
        assert str(tmp_path / "lab-a-fabricgym" / "fabric" / "bound") in msg
        assert str(tmp_path / "lab-b-fabricgym" / "fabric" / "bound") in msg
        assert str(tmp_path / "repo" / "fabric" / "bound") in msg
        assert str(extra) in msg

    def test_suffix_must_align_on_components(self, tmp_path: Path) -> None:
        _write(tmp_path / "lab-a-fabricgym" / "fabric" / "bound" / "xx.yaml")
        with pytest.raises(FabricNameNotFound):
            resolve_label(self._paths(tmp_path), "x", "bound")

    def test_extra_dirs_overlap_with_hierarchy_no_ambiguity(self, tmp_path: Path) -> None:
        f = _write(tmp_path / "repo" / "fabric" / "specs" / "my-spec.yaml")
        paths = self._paths(tmp_path)
        # extra_dirs overlaps with library specs dir; same file should appear once
        result = resolve_label(
            paths, "my-spec", "specs", extra_dirs=[tmp_path / "repo" / "fabric" / "specs"]
        )
        assert result == f

    def test_non_yaml_file_beside_yaml_prefers_yaml(self, tmp_path: Path) -> None:
        d = tmp_path / "lab-a-fabricgym" / "fabric" / "bound"
        d.mkdir(parents=True)
        # Create both x.yaml and x (non-yaml)
        yaml_f = d / "x.yaml"
        yaml_f.write_text("{}\n")
        (d / "x").write_text("not yaml\n")
        # Should resolve to the .yaml file only
        assert resolve_label(self._paths(tmp_path), "x", "bound") == yaml_f


@pytest.mark.unit
class TestWriteTarget:
    def _lib(self, tmp_path: Path) -> Hierarchy:
        return Hierarchy(tmp_path / "repo" / "fabric", is_library=True)

    def test_no_labs_is_library(self, tmp_path: Path) -> None:
        paths = FabricPaths(library=self._lib(tmp_path))
        assert paths.write_target_without_input(None) == paths.library

    def test_one_lab_is_automatic(self, tmp_path: Path) -> None:
        lab = Hierarchy(tmp_path / "a" / "fabric")
        paths = FabricPaths(library=self._lib(tmp_path), labs=(lab,))
        assert paths.write_target_without_input(None) == lab

    def test_several_labs_require_flag(self, tmp_path: Path) -> None:
        a, b = Hierarchy(tmp_path / "a" / "fabric"), Hierarchy(tmp_path / "b" / "fabric")
        paths = FabricPaths(library=self._lib(tmp_path), labs=(a, b))
        with pytest.raises(LabDirError, match="--lab-dir"):
            paths.write_target_without_input(None)
        assert paths.write_target_without_input(tmp_path / "b") == b

    def test_flag_must_be_configured(self, tmp_path: Path) -> None:
        paths = FabricPaths(
            library=self._lib(tmp_path), labs=(Hierarchy(tmp_path / "a" / "fabric"),)
        )
        with pytest.raises(LabDirError, match="add it to lab_dirs"):
            paths.write_target_without_input(tmp_path / "c")

    def test_flag_with_trailing_fabric_gets_tip(self, tmp_path: Path) -> None:
        a = Hierarchy(tmp_path / "a" / "fabric")
        paths = FabricPaths(library=self._lib(tmp_path), labs=(a,))
        with pytest.raises(LabDirError, match="drop the trailing /fabric"):
            paths.write_target_without_input(tmp_path / "a" / "fabric")

    def test_flag_naming_the_workspace_picks_the_library(self, tmp_path: Path) -> None:
        """The workspace root names the library, with any number of labs configured:
        Studio's Workspace lab passes it as every command's --lab-dir."""
        a, b = Hierarchy(tmp_path / "a" / "fabric"), Hierarchy(tmp_path / "b" / "fabric")
        paths = FabricPaths(library=self._lib(tmp_path), labs=(a, b))
        assert paths.write_target_without_input(tmp_path / "repo") == paths.library
        with pytest.raises(LabDirError, match="drop the trailing /fabric"):
            paths.write_target_without_input(tmp_path / "repo" / "fabric")


@pytest.mark.unit
class TestShortestUniqueTips:
    def test_identical_file_parts_fall_back_to_full_path(self, tmp_path: Path) -> None:
        from fabricgym._config.fabric_paths import _shortest_unique_tips

        # Create one file and pass it twice to _shortest_unique_tips
        # This tests the fallback when all parts are identical
        f = tmp_path / "bound" / "x.yaml"
        f.parent.mkdir(parents=True)
        f.write_text("{}\n")

        # Call _shortest_unique_tips with the same path twice (identical parts)
        tips = _shortest_unique_tips([f, f])

        # Should get two tips (one per match)
        assert len(tips) == 2
        # Both should fall back to the full path string since no tail is unique
        assert tips[0] == str(f)
        assert tips[1] == str(f)
