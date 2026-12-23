"""Which containerlab labs belong to this installation, and the plan that removes them.

Every container kind in the shared-host proposal's table is covered: mine
(labelled), mine (legacy: `clab-topo-file` under my bootstrap's `tmp/`),
another installation's (labelled), a legacy lab from another `.fabricgym`, a
plain containerlab lab, a lab of mixed ownership, and a container that is not
containerlab's at all.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fabricgym._config.installation.identity import InstallationIdentity, identity_of
from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState
from fabricgym._infrastructure.fabric import lab_ownership
from fabricgym._infrastructure.fabric.lab_ownership import (
    DockerQueryError,
    LabCleanupError,
    classify_labs,
    execute_lab_cleanup,
    list_clab_containers,
    plan_installation_cleanup,
)
from tests.unit.fake_docker import FakeContainer, FakeDocker


@pytest.fixture
def me(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> InstallationIdentity:
    home = tmp_path / "home" / "me"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    bootstrap = home / ".fabricgym"
    (bootstrap / "tmp").mkdir(parents=True)
    monkeypatch.setenv("FABRICGYM_BOOTSTRAP_DIR", str(bootstrap))
    return identity_of(bootstrap, user="me")


@pytest.fixture
def other(tmp_path: Path) -> InstallationIdentity:
    return identity_of(tmp_path / "home" / "other" / ".fabricgym", user="other")


def node(lab: str, name: str, labels: dict[str, str]) -> FakeContainer:
    return FakeContainer(
        name=f"clab-{lab}-{name}",
        labels={"containerlab": lab, "clab-node-name": name, **labels},
    )


def lab_nodes(lab: str, names: list[str], topo: Path | str, extra: dict[str, str]) -> list:
    return [node(lab, n, {"clab-topo-file": str(topo), **extra}) for n in names]


def topo_in(ident: InstallationIdentity, stem: str, *, create: bool = True) -> Path:
    path = ident.bootstrap_dir / "tmp" / f"{stem}.clab.yaml"
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("name: x\n")
    return path


def table(me: InstallationIdentity, other: InstallationIdentity, tmp_path: Path) -> list:
    """The proposal's container kinds, one lab each."""
    elsewhere = tmp_path / "srv" / "lab-host" / ".fabricgym" / "tmp" / "old.clab.yaml"
    plain = tmp_path / "home" / "me" / "labs" / "mine.clab.yaml"
    return [
        *lab_nodes("p2p-linux", ["h1", "leaf-1"], topo_in(me, "a"), me.labels()),
        *lab_nodes("leaf-spine", ["s1", "l1"], topo_in(me, "b"), {}),
        *lab_nodes("bgp-lab", ["r1", "r2"], topo_in(other, "c", create=False), other.labels()),
        *lab_nodes("old-lab", ["x1"], elsewhere, {}),
        *lab_nodes("my-own-lab", ["n1"], plain, {}),
        node("mixed", "a", {"clab-topo-file": str(topo_in(me, "d")), **me.labels()}),
        node("mixed", "b", {"clab-topo-file": str(topo_in(me, "d")), **other.labels()}),
        FakeContainer(name="postgres", labels={"com.example": "db"}),
    ]


class TestListContainers:
    def test_lists_only_containerlab_containers_with_their_labels(
        self, me, other, tmp_path, monkeypatch
    ) -> None:
        FakeDocker.of(table(me, other, tmp_path)).install(monkeypatch)
        names = {c.name for c in list_clab_containers()}
        assert "postgres" not in names
        assert "clab-p2p-linux-leaf-1" in names

    def test_by_lab_filters_on_the_containerlab_label(
        self, me, other, tmp_path, monkeypatch
    ) -> None:
        FakeDocker.of(table(me, other, tmp_path)).install(monkeypatch)
        assert {c.name for c in list_clab_containers("bgp-lab")} == {
            "clab-bgp-lab-r1",
            "clab-bgp-lab-r2",
        }

    def test_no_docker_means_no_containers(self, monkeypatch) -> None:
        def missing(*a, **k):
            raise FileNotFoundError("docker")

        monkeypatch.setattr(lab_ownership.subprocess, "run", missing)
        assert list_clab_containers() == []

    def test_a_failing_docker_is_an_error_not_an_empty_host(self, monkeypatch) -> None:
        import subprocess

        monkeypatch.setattr(
            lab_ownership.subprocess,
            "run",
            lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", "daemon down"),
        )
        with pytest.raises(DockerQueryError, match="daemon down"):
            list_clab_containers()


class TestClassify:
    def classify(self, me, other, tmp_path, monkeypatch):
        FakeDocker.of(table(me, other, tmp_path)).install(monkeypatch)
        return classify_labs(me, list_clab_containers())

    def test_owned_is_exactly_my_labelled_and_my_legacy_lab(
        self, me, other, tmp_path, monkeypatch
    ) -> None:
        owned, _ = self.classify(me, other, tmp_path, monkeypatch)
        assert {(o.lab, o.ownership) for o in owned} == {
            ("p2p-linux", "label"),
            ("leaf-spine", "topo-file"),
        }

    def test_labs_group_by_the_containerlab_label_not_the_name(
        self, me, other, tmp_path, monkeypatch
    ) -> None:
        owned, _ = self.classify(me, other, tmp_path, monkeypatch)
        p2p = next(o for o in owned if o.lab == "p2p-linux")
        # `rsplit("-", 1)` would have filed leaf-1 under a lab called p2p-linux-leaf.
        assert set(p2p.containers) == {"clab-p2p-linux-h1", "clab-p2p-linux-leaf-1"}
        assert p2p.topo_file == str(topo_in(me, "a"))

    def test_every_other_lab_is_not_ours_with_its_reason(
        self, me, other, tmp_path, monkeypatch
    ) -> None:
        _, foreign = self.classify(me, other, tmp_path, monkeypatch)
        by_lab = {f.lab: f for f in foreign}
        assert set(by_lab) == {"bgp-lab", "old-lab", "my-own-lab", "mixed"}
        assert by_lab["bgp-lab"].owner_user == "other"
        assert "another installation" in by_lab["bgp-lab"].reason
        assert "probably deployed by FabricGym" in by_lab["old-lab"].reason
        assert "not deployed by FabricGym" in by_lab["my-own-lab"].reason
        assert "mixed ownership" in by_lab["mixed"].reason
        assert len(by_lab["mixed"].containers) == 2

    def test_a_lab_from_my_other_installation_gets_the_manual_command(
        self, me, tmp_path, monkeypatch
    ) -> None:
        mine_elsewhere = identity_of(tmp_path / "home" / "me" / "old" / ".fabricgym", user="me")
        topo = topo_in(mine_elsewhere, "z", create=False)
        FakeDocker.of(lab_nodes("moved", ["n"], topo, mine_elsewhere.labels())).install(monkeypatch)
        [], [moved] = classify_labs(me, list_clab_containers())
        assert moved.manual_command == f"containerlab destroy -t {topo}"

    def test_a_legacy_fabricgym_lab_under_my_home_gets_the_manual_command(
        self, me, tmp_path, monkeypatch
    ) -> None:
        topo = tmp_path / "home" / "me" / "gone" / ".fabricgym" / "tmp" / "q.clab.yaml"
        FakeDocker.of(lab_nodes("orphan", ["n"], topo, {})).install(monkeypatch)
        [], [orphan] = classify_labs(me, list_clab_containers())
        assert orphan.manual_command == f"containerlab destroy -t {topo}"

    def test_another_users_lab_gets_no_command_and_no_path(
        self, me, other, tmp_path, monkeypatch
    ) -> None:
        _, foreign = self.classify(me, other, tmp_path, monkeypatch)
        bgp = next(f for f in foreign if f.lab == "bgp-lab")
        assert bgp.manual_command is None
        assert str(other.bootstrap_dir) not in repr(bgp)

    def test_a_plain_containerlab_lab_gets_no_command(
        self, me, other, tmp_path, monkeypatch
    ) -> None:
        _, foreign = self.classify(me, other, tmp_path, monkeypatch)
        assert next(f for f in foreign if f.lab == "my-own-lab").manual_command is None


def deployed_file(path: Path, topo: Path | str, *, destroyed: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    DeployedTopology(
        name=path.stem,
        state=DeploymentState.DESTROYED if destroyed else DeploymentState.DEPLOYED,
        platform="containerlab",
        nodes=[],
        links=[],
        platform_stash={"containerlab": {"lab_name": path.stem, "topo_file": str(topo)}},
    ).save_yaml(path)
    return path


class TestPlan:
    def test_plan_lists_owned_labs_steps_and_matching_deployed_files(
        self, me, other, tmp_path, monkeypatch
    ) -> None:
        fake = FakeDocker.of(table(me, other, tmp_path)).install(monkeypatch)
        live = deployed_file(tmp_path / "ws" / "fabric" / "deployed" / "p2p.yaml", topo_in(me, "a"))
        done = deployed_file(
            tmp_path / "ws" / "fabric" / "deployed" / "old.yaml", topo_in(me, "a"), destroyed=True
        )
        unrelated = deployed_file(tmp_path / "ws" / "fabric" / "deployed" / "u.yaml", "/x.yaml")
        plan = plan_installation_cleanup(me, [live, done, unrelated])
        assert fake.removal_calls == []
        labs = {lc.lab.lab: lc for lc in plan.labs}
        assert labs["p2p-linux"].deployed_files == (live,)
        assert [s.action for s in labs["p2p-linux"].steps] == ["remove-lab", "mark-destroyed"]
        assert f"containerlab destroy -t {topo_in(me, 'a')}" in labs["p2p-linux"].steps[0].summary
        assert [s.action for s in labs["leaf-spine"].steps] == ["remove-lab"]

    def test_a_missing_topology_file_plans_removal_of_the_owned_containers_only(
        self, me, tmp_path, monkeypatch
    ) -> None:
        gone = topo_in(me, "gone", create=False)
        FakeDocker.of(lab_nodes("lost", ["a", "b"], gone, me.labels())).install(monkeypatch)
        [lc] = plan_installation_cleanup(me, []).labs
        [step] = lc.steps
        assert step.action == "remove-containers"
        assert "docker rm -f" in step.summary and "is gone" in step.summary
        assert "clab-lost-a" in step.summary and "clab-lost-b" in step.summary

    def test_json_has_the_proposal_shape_without_owner_bootstrap_paths(
        self, me, other, tmp_path, monkeypatch
    ) -> None:
        FakeDocker.of(table(me, other, tmp_path)).install(monkeypatch)
        payload = plan_installation_cleanup(me, []).to_json()
        assert payload["scope"] == "installation"
        assert payload["bootstrap_dir"] == str(me.bootstrap_dir)
        lab = next(lab for lab in payload["labs"] if lab["lab"] == "p2p-linux")
        assert set(lab) == {
            "lab",
            "ownership",
            "topo_file",
            "containers",
            "deployed_files",
            "steps",
        }
        assert lab["steps"][0]["action"] == "remove-lab"
        bgp = next(f for f in payload["not_ours"] if f["lab"] == "bgp-lab")
        assert bgp == {
            "lab": "bgp-lab",
            "containers": 2,
            "owner_user": "other",
            "reason": bgp["reason"],
            "manual_command": None,
        }
        assert str(other.bootstrap_dir) not in json.dumps(payload)


class TestExecute:
    def test_execution_runs_exactly_the_planned_steps(
        self, me, other, tmp_path, monkeypatch
    ) -> None:
        mine = {"clab-p2p-linux-h1", "clab-p2p-linux-leaf-1"}
        fake = FakeDocker.of(table(me, other, tmp_path), removable=mine).install(monkeypatch)
        live = deployed_file(tmp_path / "ws" / "fabric" / "deployed" / "p2p.yaml", topo_in(me, "a"))
        plan = plan_installation_cleanup(me, [live])
        lc = next(lc for lc in plan.labs if lc.lab.lab == "p2p-linux")
        marked: list[Path] = []
        executed = execute_lab_cleanup(lc, mark_destroyed=marked.append)
        assert executed == list(lc.steps)
        assert fake.destroyed_topo_files == [str(topo_in(me, "a"))]
        assert set(fake.removed) == mine
        assert marked == [live]

    def test_fallback_removes_that_labs_containers_only(self, me, tmp_path, monkeypatch) -> None:
        gone = topo_in(me, "gone", create=False)
        fake = FakeDocker.of(
            lab_nodes("lost", ["a", "b"], gone, me.labels()),
            removable={"clab-lost-a", "clab-lost-b"},
        ).install(monkeypatch)
        [lc] = plan_installation_cleanup(me, []).labs
        execute_lab_cleanup(lc, mark_destroyed=lambda p: None)
        assert fake.removal_calls == [["docker", "rm", "-f", "clab-lost-a", "clab-lost-b"]]

    def test_a_failed_destroy_raises_and_marks_nothing(self, me, tmp_path, monkeypatch) -> None:
        topo = topo_in(me, "a")
        fake = FakeDocker.of(lab_nodes("p2p", ["h1"], topo, me.labels())).install(monkeypatch)
        fake.failing_topo_files.add(str(topo))
        live = deployed_file(tmp_path / "ws" / "fabric" / "deployed" / "p2p.yaml", topo)
        [lc] = plan_installation_cleanup(me, [live]).labs
        marked: list[Path] = []
        with pytest.raises(LabCleanupError, match="destroy blew up"):
            execute_lab_cleanup(lc, mark_destroyed=marked.append)
        assert marked == []
