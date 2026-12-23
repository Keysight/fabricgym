"""Setup components, discovery and the install/initialize steps (docs/site/contributing/design/installation.md#plugins)."""

import builtins
from collections.abc import Iterator
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from fabricgym._config.installation import components
from fabricgym._config.installation.components import (
    SETUP_GROUP,
    InitializeDeclined,
    SetupComponent,
    SetupContext,
    discover_components,
    run_initialize,
    run_install,
)
from fabricgym._config.installation.notices import Notice, add_sink
from fabricgym._config.installation.record import PluginRecord

pytestmark = pytest.mark.unit


@pytest.fixture
def notices() -> Iterator[list[Notice]]:
    got: list[Notice] = []
    remove = add_sink(got.append)
    yield got
    remove()


def make_ctx(tmp_path: Path, name: str = "demo-plugin") -> SetupContext:
    bootstrap = tmp_path / ".fabricgym"
    bootstrap.mkdir(exist_ok=True)
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    return SetupContext(
        component=name,
        bootstrap_dir=bootstrap,
        workspace=workspace,
        notice=components.emit,
    )


def patch_entry_points(monkeypatch: pytest.MonkeyPatch, eps: list[EntryPoint]) -> None:
    def fake(*, group: str) -> list[EntryPoint]:
        assert group == SETUP_GROUP
        return eps

    monkeypatch.setattr(components.importlib.metadata, "entry_points", fake)


def ep(name: str, value: str) -> EntryPoint:
    return EntryPoint(name=name, value=value, group=SETUP_GROUP)


def test_group_name() -> None:
    assert SETUP_GROUP == "fabricgym.setup"


def test_core_is_first(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_entry_points(monkeypatch, [])
    found = discover_components()
    assert [c.name for c in found] == ["fabricgym"]
    assert found[0].shipped is not None


def test_entry_point_component_discovered(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_entry_points(
        monkeypatch,
        [
            ep("zeta", "tests.unit.installation.fake_components:zeta"),
            ep("alpha", "tests.unit.installation.fake_components:alpha"),
        ],
    )
    assert [c.name for c in discover_components()] == ["fabricgym", "alpha", "zeta"]


def test_broken_entry_point_is_skipped_with_notice(
    monkeypatch: pytest.MonkeyPatch, notices: list[Notice]
) -> None:
    patch_entry_points(
        monkeypatch,
        [
            ep("broken", "tests.unit.installation.no_such_module:thing"),
            ep("wrongtype", "tests.unit.installation.fake_components:not_a_component"),
            ep("alpha", "tests.unit.installation.fake_components:alpha"),
        ],
    )
    assert [c.name for c in discover_components()] == ["fabricgym", "alpha"]
    messages = [n.message for n in notices]
    assert any("broken" in m for m in messages)
    assert any("wrongtype" in m for m in messages)


def test_install_never_prompts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> str:
        raise AssertionError("install must not prompt")

    monkeypatch.setattr(builtins, "input", boom)
    monkeypatch.setattr(components, "installed_version", lambda name: "1.0")

    def prompting(_ctx: SetupContext) -> None:
        input("which?")

    comp = SetupComponent(name="demo-plugin", install=prompting)
    rec = run_install(comp, make_ctx(tmp_path))
    assert rec.pending is True
    assert rec.note == "install must not prompt"
    assert set(SetupContext.__dataclass_fields__) == {
        "component",
        "bootstrap_dir",
        "workspace",
        "notice",
        "files",
        "lab_fabric_dirs",
    }


def test_reinstall_keeps_initialized_editable_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(components, "installed_version", lambda name: "2.0")
    prev = PluginRecord(version="1.0", editable=True, fingerprint="fp", initialized=True)
    rec = run_install(SetupComponent(name="demo-plugin"), make_ctx(tmp_path), prev)
    assert (rec.version, rec.editable, rec.fingerprint, rec.initialized) == (
        "2.0",
        True,
        "fp",
        True,
    )
    assert rec.pending is False


def test_failed_reinstall_keeps_initialized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(components, "installed_version", lambda name: "2.0")

    def fail(_ctx: SetupContext) -> None:
        raise RuntimeError("nope")

    prev = PluginRecord(version="1.0", initialized=True)
    rec = run_install(SetupComponent(name="demo-plugin", install=fail), make_ctx(tmp_path), prev)
    assert rec.pending is True
    assert rec.initialized is True
    assert rec.note == "nope"


def test_raising_sink_does_not_lose_pending_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, notices: list[Notice]
) -> None:
    monkeypatch.setattr(components, "installed_version", lambda name: "2.0")

    def bad_sink(_n: Notice) -> None:
        raise RuntimeError("sink broke")

    remove = add_sink(bad_sink)

    def fail(_ctx: SetupContext) -> None:
        raise RuntimeError("nope")

    try:
        rec = run_install(SetupComponent(name="demo-plugin", install=fail), make_ctx(tmp_path))
    finally:
        remove()
    assert rec.pending is True
    assert any("nope" in n.message for n in notices)


def test_failed_install_is_recorded_pending_and_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, notices: list[Notice]
) -> None:
    monkeypatch.setattr(components, "installed_version", lambda name: "2.0")
    calls = {"n": 0}

    def flaky(_ctx: SetupContext) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("disk on fire")

    comp = SetupComponent(name="demo-plugin", install=flaky)
    ctx = make_ctx(tmp_path)
    first = run_install(comp, ctx)
    assert first.pending is True
    assert first.note == "disk on fire"
    assert first.version == "2.0"
    assert any("demo-plugin" in n.message and "disk on fire" in n.message for n in notices)
    second = run_install(comp, ctx)
    assert second.pending is False
    assert second.note is None
    assert calls["n"] == 2


def test_install_copies_shipped_files_into_ctx_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(components, "installed_version", lambda name: "1.0")
    src = tmp_path / "src.txt"
    src.write_text("hello")
    ctx = make_ctx(tmp_path)
    comp = SetupComponent(name="demo-plugin", shipped=lambda: {"recipes/a.txt": src})
    rec = run_install(comp, ctx)
    assert rec.pending is False
    assert (ctx.workspace / "recipes/a.txt").read_text() == "hello"
    assert set(ctx.files) == {"recipes/a.txt"}


def test_initialize_runs_once_then_marks_initialized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = {"n": 0}

    def heavy(_ctx: SetupContext) -> None:
        ran["n"] += 1

    comp = SetupComponent(name="demo-plugin", initialize=heavy)
    ctx = make_ctx(tmp_path)
    record = PluginRecord(version="1.0")
    record = run_initialize(comp, ctx, record)
    assert record.initialized is True
    assert record.note is None
    again = run_initialize(comp, ctx, record)
    assert again.initialized is True
    assert ran["n"] == 1


def test_initialize_may_decline_and_record_why(tmp_path: Path) -> None:
    def decline(_ctx: SetupContext) -> None:
        raise InitializeDeclined("platform not supported")

    comp = SetupComponent(name="demo-plugin", initialize=decline)
    record = run_initialize(comp, make_ctx(tmp_path), PluginRecord(version="1.0"))
    assert record.initialized is False
    assert record.note == "platform not supported"


def test_initialize_failure_propagates(tmp_path: Path) -> None:
    def bad(_ctx: SetupContext) -> None:
        raise RuntimeError("no uv")

    comp = SetupComponent(name="demo-plugin", initialize=bad)
    with pytest.raises(RuntimeError, match="no uv"):
        run_initialize(comp, make_ctx(tmp_path), PluginRecord(version="1.0"))


def test_component_without_initialize_is_initialized(tmp_path: Path) -> None:
    comp = SetupComponent(name="demo-plugin")
    record = run_initialize(comp, make_ctx(tmp_path), PluginRecord(version="1.0"))
    assert record.initialized is True


def test_state_dir_is_under_plugins_and_created_on_use(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    expected = ctx.bootstrap_dir / "plugins" / "demo-plugin"
    assert not expected.exists()
    assert ctx.state_dir == expected
    assert expected.is_dir()
