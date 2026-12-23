import pytest

from fabricgym._cli.run import RunTopologyConflict, resolve_run_topology

pytestmark = pytest.mark.usefixtures("cwd_workspace")


class TestRunTopologyResolver:
    def test_only_bound_exists(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "fabric" / "bound").mkdir(parents=True)
        (tmp_path / "fabric" / "deployed").mkdir(parents=True)
        bound = tmp_path / "fabric" / "bound" / "X.yaml"
        bound.write_text(
            "file_kind: bound_topology\nname: t\ntemplate: c\nparams: {}\n"
            "platform: physical\nnodes: []\nlinks: []\n"
        )
        result = resolve_run_topology("X")
        assert result == bound

    def test_only_deployed_exists(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "fabric" / "deployed").mkdir(parents=True)
        deployed = tmp_path / "fabric" / "deployed" / "X.yaml"
        deployed.write_text(
            "file_kind: deployed_topology\nname: t\nstate: deployed\n"
            "platform: physical\nnodes: []\nlinks: []\n"
            "measured_bandwidth_gbps: null\nplatform_stash: {}\n"
            "bound_source_hash: abcdef\n"
        )
        result = resolve_run_topology("X")
        assert result == deployed

    def test_explicit_path_to_existing_file(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)  # not the clone's own fabric/ and lab dirs
        existing = tmp_path / "explicit.yaml"
        existing.write_text(
            "file_kind: bound_topology\nname: t\ntemplate: c\nparams: {}\n"
            "platform: physical\nnodes: []\nlinks: []\n"
        )
        result = resolve_run_topology(str(existing))
        assert result == existing

    def test_dual_hit_consistent(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "fabric" / "bound").mkdir(parents=True)
        (tmp_path / "fabric" / "deployed").mkdir(parents=True)
        bound = tmp_path / "fabric" / "bound" / "X.yaml"
        bound.write_text(
            "file_kind: bound_topology\nname: t\ntemplate: c\nparams: {}\n"
            "platform: physical\nnodes: []\nlinks: []\n"
        )
        from fabricgym._domain.fabric.bound import BoundTopology

        h = BoundTopology.load_yaml(bound).content_hash()
        deployed = tmp_path / "fabric" / "deployed" / "X.yaml"
        deployed.write_text(
            "file_kind: deployed_topology\nname: t\nstate: deployed\n"
            "platform: physical\nnodes: []\nlinks: []\n"
            "measured_bandwidth_gbps: null\nplatform_stash: {}\n"
            f"bound_source_hash: {h}\n"
        )
        result = resolve_run_topology("X")
        assert result == deployed

    def test_dual_hit_stale_raises(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "fabric" / "bound").mkdir(parents=True)
        (tmp_path / "fabric" / "deployed").mkdir(parents=True)
        bound = tmp_path / "fabric" / "bound" / "X.yaml"
        bound.write_text(
            "file_kind: bound_topology\nname: t\ntemplate: c\nparams: {}\n"
            "platform: physical\nnodes: []\nlinks: []\n"
        )
        deployed = tmp_path / "fabric" / "deployed" / "X.yaml"
        deployed.write_text(
            "file_kind: deployed_topology\nname: t\nstate: deployed\n"
            "platform: physical\nnodes: []\nlinks: []\n"
            "measured_bandwidth_gbps: null\nplatform_stash: {}\n"
            "bound_source_hash: deadbeef\n"
        )
        with pytest.raises(RunTopologyConflict) as exc:
            resolve_run_topology("X")
        # The way out is a cleanup, then a deploy: a deploy over an undestroyed one is
        # refused (physical) or finds the lab already there (containerlab).
        message = str(exc.value)
        assert "fabricgym cleanup fabric -t X" in message
        assert "fabricgym fabric deploy -t X -o X" in message
        assert message.index("cleanup fabric") < message.index("fabric deploy")

    def test_dual_hit_legacy_null_hash(self, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "fabric" / "bound").mkdir(parents=True)
        (tmp_path / "fabric" / "deployed").mkdir(parents=True)
        bound = tmp_path / "fabric" / "bound" / "X.yaml"
        bound.write_text(
            "file_kind: bound_topology\nname: t\ntemplate: c\nparams: {}\n"
            "platform: physical\nnodes: []\nlinks: []\n"
        )
        deployed = tmp_path / "fabric" / "deployed" / "X.yaml"
        deployed.write_text(
            "file_kind: deployed_topology\nname: t\nstate: deployed\n"
            "platform: physical\nnodes: []\nlinks: []\n"
            "measured_bandwidth_gbps: null\nplatform_stash: {}\n"
            "bound_source_hash: null\n"
        )
        result = resolve_run_topology("X")
        assert result == deployed
        # Warning should appear on stderr
        captured = capsys.readouterr()
        assert "bound_source_hash" in captured.err or "no bound_source_hash" in captured.err

    def test_neither_exists_raises(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "fabric" / "bound").mkdir(parents=True)
        (tmp_path / "fabric" / "deployed").mkdir(parents=True)
        with pytest.raises(FileNotFoundError):
            resolve_run_topology("missing")

    def test_deployed_resolves_via_labs_yaml_lab_dirs(self, tmp_path, monkeypatch):
        """A deployed file in a labs.yaml `lab_dirs` lab must be found."""
        repo = tmp_path / "repo"
        repo.mkdir()
        monkeypatch.chdir(repo)
        # External lab repo (e.g. ~/labs/lab-a-fabricgym)
        external = tmp_path / "external"
        (external / "fabric" / "deployed").mkdir(parents=True)
        deployed = external / "fabric" / "deployed" / "X.yaml"
        deployed.write_text(
            "file_kind: deployed_topology\nname: t\nstate: deployed\n"
            "platform: physical\nnodes: []\nlinks: []\n"
            "measured_bandwidth_gbps: null\nplatform_stash: {}\n"
            "bound_source_hash: abcdef\n"
        )
        # Point labs.yaml at the external lab
        (repo / "config").mkdir()
        (repo / "config" / "labs.yaml").write_text(f"lab_dirs:\n  - {external}\n")
        result = resolve_run_topology("X")
        assert result == deployed

    def test_bound_resolves_via_labs_yaml_lab_dirs(self, tmp_path, monkeypatch):
        """A bound file in a labs.yaml `lab_dirs` lab must be found."""
        repo = tmp_path / "repo"
        repo.mkdir()
        monkeypatch.chdir(repo)
        external = tmp_path / "external"
        (external / "fabric" / "bound").mkdir(parents=True)
        bound = external / "fabric" / "bound" / "X.yaml"
        bound.write_text(
            "file_kind: bound_topology\nname: t\ntemplate: c\nparams: {}\n"
            "platform: physical\nnodes: []\nlinks: []\n"
        )
        (repo / "config").mkdir()
        (repo / "config" / "labs.yaml").write_text(f"lab_dirs:\n  - {external}\n")
        result = resolve_run_topology("X")
        assert result == bound

    def test_same_label_in_two_labs_is_ambiguous(self, tmp_path, monkeypatch):
        from fabricgym._config.fabric_paths import FabricLabelAmbiguous

        repo = tmp_path / "repo"
        repo.mkdir()
        monkeypatch.chdir(repo)
        for lab in ("lab-a", "lab-b"):
            d = tmp_path / lab / "fabric" / "deployed"
            d.mkdir(parents=True)
            (d / "t.yaml").write_text("{}\n")
        (repo / "config").mkdir()
        (repo / "config" / "labs.yaml").write_text(
            f"lab_dirs:\n  - {tmp_path / 'lab-a'}\n  - {tmp_path / 'lab-b'}\n"
        )
        with pytest.raises(FabricLabelAmbiguous):
            resolve_run_topology("t")

    def test_bound_pair_is_looked_up_in_deployed_hierarchy(self, tmp_path, monkeypatch):
        repo = tmp_path / "repo"
        repo.mkdir()
        monkeypatch.chdir(repo)
        dep = tmp_path / "lab-a" / "fabric" / "deployed"
        dep.mkdir(parents=True)
        (dep / "t.yaml").write_text("{}\n")
        other_bound = tmp_path / "lab-b" / "fabric" / "bound"
        other_bound.mkdir(parents=True)
        (other_bound / "t.yaml").write_text("{}\n")
        (repo / "config").mkdir()
        (repo / "config" / "labs.yaml").write_text(
            f"lab_dirs:\n  - {tmp_path / 'lab-a'}\n  - {tmp_path / 'lab-b'}\n"
        )
        assert resolve_run_topology("t") == dep / "t.yaml"


class TestRunMigrationError:
    def test_old_write_path_config_is_a_clean_error(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner

        from fabricgym._cli.run import run_app

        monkeypatch.chdir(tmp_path)
        (tmp_path / "config").mkdir()
        (tmp_path / "lab-a" / "fabric").mkdir(parents=True)
        (tmp_path / "config" / "labs.yaml").write_text(
            f"write_path: {tmp_path / 'lab-a' / 'fabric'}\n"
        )
        result = CliRunner().invoke(run_app, ["traffic", "-t", "somelabel"], env={"COLUMNS": "300"})
        assert result.exit_code == 1, result.output
        assert result.exception is None or isinstance(result.exception, SystemExit), repr(
            result.exception
        )
        assert "lab_dirs:" in result.output
