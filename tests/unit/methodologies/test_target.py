from pathlib import Path

import pytest
from pydantic import BaseModel

from fabricgym import methodologies as ex
from tests.unit.methodologies.fixtures import deployed_two_hosts


def test_run_on_uses_the_runner_and_names_unknown_nodes(tmp_path):
    calls = []
    t = ex.Target(
        "lab",
        deployed_two_hosts(),
        tmp_path,
        runner=lambda n, c, to: calls.append((n, c, to)) or "ok",
    )
    assert t.run_on("h1", "true") == "ok"
    assert calls == [("h1", "true", 60.0)]
    with pytest.raises(ex.TargetError, match="h9"):
        t.run_on("h9", "true")


def test_runner_failure_is_a_target_error(tmp_path):
    def boom(n, c, to):
        raise RuntimeError("exit 1")

    t = ex.Target("lab", deployed_two_hosts(), tmp_path, runner=boom)
    with pytest.raises(ex.TargetError, match="h1.*true.*exit 1"):
        t.run_on("h1", "true")


def test_nodes_lists_every_node(tmp_path):
    assert ex.Target("lab", deployed_two_hosts(), tmp_path).nodes() == ["h1", "h2", "l1", "s1"]


def test_default_runner_builds_the_nodes_executor_and_returns_stripped_stdout(
    tmp_path, monkeypatch
):
    seen = {}

    class FakeExecutor:
        def execute(self, command, timeout=30):
            seen["call"] = (command, timeout)
            return type("R", (), {"stdout": " out\n"})()

    def create(config, store=None):
        seen["config"] = config
        seen["store"] = store
        return FakeExecutor()

    monkeypatch.setattr("fabricgym._infrastructure.fabric.executor_factory.create_executor", create)
    topo = deployed_two_hosts()
    t = ex.Target("lab", topo, tmp_path, credential_store="store")
    assert t.run_on("h2", "ip a", timeout=5.0) == "out"
    assert seen["call"] == ("ip a", 5)
    assert seen["config"] is topo.nodes[1].executor and seen["store"] == "store"
    t.run_on("h2", "ip a", timeout=0.5)
    assert seen["call"] == ("ip a", 1)
    t.run_on("h2", "ip a", timeout=1.2)
    assert seen["call"] == ("ip a", 2)


def test_executor_construction_failure_is_a_target_error(tmp_path):
    topo = deployed_two_hosts()
    topo.nodes[0].executor.type = "ixos"
    with pytest.raises(ex.TargetError, match="h1"):
        ex.Target("lab", topo, tmp_path).run_on("h1", "true")


def test_fixture_keeps_a_leaf_spine_link_for_the_link_failure_tests():
    from fabricgym._methodologies.link_failure.methodology import failure_locations

    assert failure_locations(deployed_two_hosts())


class _Plain(BaseModel):
    level: int = 1


class _Needs(BaseModel):
    config: Path
    level: int = 1


class _Nested(BaseModel):
    inner: _Needs | None = None


def _with_plugins(plugins, site_dir="/sites/lab"):
    return deployed_two_hosts().model_copy(update={"plugins": plugins, "site_dir": site_dir})


def test_plugin_settings_resolve_paths_against_site_dir(tmp_path):
    t = ex.Target("lab", _with_plugins({"acme": {"config": "kt/run.yaml", "level": 3}}), tmp_path)
    got = t.plugin_settings("acme", _Needs)
    assert got.config == Path("/sites/lab/kt/run.yaml")
    assert got.level == 3


def test_plugin_settings_error_names_field(tmp_path):
    t = ex.Target("lab", _with_plugins({"acme": {"config": "a", "level": "high"}}), tmp_path)
    with pytest.raises(ex.TargetError, match=r"^lab: site plugins\.acme: level: "):
        t.plugin_settings("acme", _Needs)


def test_missing_block_validates_empty(tmp_path):
    t = ex.Target("lab", _with_plugins({}), tmp_path)
    assert t.plugin_settings("acme", _Plain) == _Plain()
    with pytest.raises(ex.TargetError, match=r"site plugins\.acme: config: "):
        t.plugin_settings("acme", _Needs)


def test_path_model_without_site_dir_is_refused(tmp_path):
    t = ex.Target("lab", _with_plugins({"acme": {"config": "a"}}, site_dir=None), tmp_path)
    for model in (_Needs, _Nested):
        with pytest.raises(ex.TargetError, match="lab: no site directory recorded; redeploy"):
            t.plugin_settings("acme", model)
    assert t.plugin_settings("acme", _Plain) == _Plain()
