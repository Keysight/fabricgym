"""The public installation API (docs/site/contributing/design/installation.md)."""

import multiprocessing
import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml

from fabricgym import installation
from fabricgym._config.installation import api as installation_api
from fabricgym._config.installation import components, reconcile, wizard
from fabricgym._config.installation.components import (
    InitializeDeclined,
    SetupComponent,
    SetupContext,
)
from fabricgym._config.installation.locate import BOOTSTRAP_ENV
from fabricgym._config.installation.locks import InstallLock, RunInProgressError, RunLock
from fabricgym._config.installation.notices import Notice, add_sink
from fabricgym._config.installation.payload import (
    PayloadSource,
    file_hash,
    fingerprint,
    shipped_files,
)
from fabricgym._config.installation.record import (
    HEADER,
    CoreRecord,
    InstallRecord,
    PluginRecord,
    read_record,
)
from fabricgym._config.installation.versions import PINNED_ENV, VersionChangedError

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def make_payload(src: Path) -> None:
    write(src / "config/fabricgym.yaml", "results:\n  base_dir: results\n")
    write(src / "config/labs.yaml.example", (REPO / "config/labs.yaml.example").read_text())
    write(src / "fabric/profiles/a.yaml", "name: a\n")
    write(src / "telemetry/docker-compose.yml", "services: {}\n")


def core_from(src: Path) -> SetupComponent:
    return SetupComponent(
        name="fabricgym", shipped=lambda: shipped_files(PayloadSource(src, "tree"))
    )


@dataclass
class Env:
    tmp: Path
    home: Path
    cwd: Path
    src: Path
    versions: dict[str, str]
    plugins: list[SetupComponent] = field(default_factory=list)
    editable: dict[str, bool] = field(default_factory=dict)
    core: SetupComponent | None = None

    @property
    def home_bootstrap(self) -> Path:
        return self.home / ".fabricgym"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    home = tmp_path / "home"
    home.mkdir()
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("FABRICGYM_BOOTSTRAP_DIR", raising=False)
    monkeypatch.chdir(cwd)
    src = tmp_path / "src"
    make_payload(src)
    e = Env(tmp=tmp_path, home=home, cwd=cwd, src=src, versions={"fabricgym": "0.16.0"})
    e.core = core_from(src)
    monkeypatch.setattr(components, "installed_version", lambda name: e.versions[name])
    monkeypatch.setattr(reconcile, "discover_components", lambda: [e.core, *e.plugins])
    monkeypatch.setattr(reconcile, "editable", lambda name: e.editable.get(name, False))
    return e


@pytest.fixture
def notices() -> Iterator[list[Notice]]:
    got: list[Notice] = []
    remove = add_sink(got.append)
    yield got
    remove()


def setup_home(
    env: Env, answers: Mapping[str, str] | None = None, dry_run: bool = False
) -> installation.SetupReport:
    return installation.setup(
        workspace=env.tmp / "ws",
        bootstrap_dir=env.home_bootstrap,
        answers=answers,
        dry_run=dry_run,
    )


def plugin(
    name: str,
    shipped: Mapping[str, Path] | None = None,
    install: Callable[[SetupContext], None] | None = None,
) -> SetupComponent:
    return SetupComponent(
        name=name, shipped=(lambda: dict(shipped)) if shipped else None, install=install
    )


def test_open_raises_with_no_installation(env: Env) -> None:
    with pytest.raises(installation.NoInstallationError, match="Run: fabricgym setup"):
        installation.open()


def test_current_is_cached_per_process(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    setup_home(env)
    first = installation.current()
    calls: list[object] = []
    monkeypatch.setattr(installation_api, "open", lambda **kw: calls.append(kw))
    assert installation.current() is first
    assert calls == []


def test_current_does_not_refresh(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    setup_home(env)
    seen: list[bool] = []
    real_open = installation_api.open

    def spy(**kw: Any) -> object:
        seen.append(kw["refresh"])
        return real_open(**kw)

    monkeypatch.setattr(installation_api, "open", spy)
    installation.current()
    assert seen == [False]


def test_current_follows_the_bootstrap_env(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    setup_home(env)
    other = installation.setup(
        workspace=env.tmp / "ws2", bootstrap_dir=env.tmp / "b2" / ".fabricgym"
    )
    assert installation.current().workspace == (env.tmp / "ws").resolve()
    monkeypatch.setenv("FABRICGYM_BOOTSTRAP_DIR", str(other.bootstrap_dir))
    assert installation.current().workspace == (env.tmp / "ws2").resolve()


def test_current_follows_cwd_and_home(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    setup_home(env)
    assert installation.current().rule == "home"
    elsewhere = env.tmp / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    installation.setup(workspace=elsewhere, bootstrap_dir=elsewhere / ".fabricgym")
    assert installation.current().rule == "cwd"
    monkeypatch.setenv("HOME", str(env.tmp / "nobody"))
    monkeypatch.chdir(env.cwd)
    with pytest.raises(installation.NoInstallationError):
        installation.current()


def test_setup_and_refresh_drop_the_cached_installation(env: Env) -> None:
    setup_home(env)
    first = installation.current()
    installation.setup(workspace=env.tmp / "ws", bootstrap_dir=env.home_bootstrap)
    second = installation.current()
    assert second is not first
    installation.refresh(second)
    assert installation.current() is not second


def test_dry_run_keeps_the_cached_installation(env: Env) -> None:
    setup_home(env)
    first = installation.current()
    installation.refresh(first, dry_run=True)
    setup_home(env, dry_run=True)
    assert installation.current() is first


def test_current_raises_with_no_installation(env: Env) -> None:
    with pytest.raises(installation.NoInstallationError, match="Run: fabricgym setup"):
        installation.current()


def test_prime_current_serves_the_given_installation(env: Env) -> None:
    setup_home(env)
    inst = installation.open()
    installation_api.prime_current(inst)
    assert installation.current() is inst


def test_setup_creates_bootstrap_and_workspace_tree(env: Env) -> None:
    report = setup_home(env)
    ws = (env.tmp / "ws").resolve()

    assert report.workspace == ws
    assert report.bootstrap_dir == env.home_bootstrap
    assert (env.home_bootstrap / "fabricgym.yaml").read_text().startswith(HEADER)
    for sub in ("runs", "reports", "experiments"):
        assert (ws / "results" / sub).is_dir()
    for rel in ("config/fabricgym.yaml", "fabric/profiles/a.yaml", "telemetry/docker-compose.yml"):
        assert (ws / rel).is_file()
    assert (ws / "config/labs.yaml.example").is_file()
    labs = (ws / "config/labs.yaml").read_text()
    assert labs.startswith((env.src / "config/labs.yaml.example").read_text())
    assert yaml.safe_load(labs) == {"lab_dirs": []}
    assert (ws / ".gitignore").is_file()
    assert (ws / "config/fabricgym.local.yaml").is_file()
    assert ws in report.created
    assert ws / "config/labs.yaml" in report.created
    assert "fabric/profiles/a.yaml" in report.refresh.added
    assert report.pending == ()
    assert report.warning is None
    assert read_record(env.home_bootstrap).fabricgym.version == "0.16.0"


def test_setup_in_a_clone_copies_nothing(env: Env) -> None:
    clone = env.src
    env.editable["fabricgym"] = True
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in clone.rglob("*") if p.is_file()}

    report = installation.setup(workspace=clone, bootstrap_dir=clone / ".fabricgym")

    assert report.refresh.added == []
    assert report.refresh.updated == []
    for path, (content, mtime) in before.items():
        assert (path.read_bytes(), path.stat().st_mtime_ns) == (content, mtime)
    record = read_record(clone / ".fabricgym")
    assert record.files == {}
    assert record.workspace == "."
    assert record.fabricgym.editable is True
    assert record.fabricgym.fingerprint == fingerprint(shipped_files(PayloadSource(clone, "tree")))
    assert (clone / "results/runs").is_dir()
    assert (clone / "config/labs.yaml").is_file()


def test_setup_portable_writes_relative_pointer(env: Env) -> None:
    installation.setup(workspace=env.cwd, bootstrap_dir=env.cwd / ".fabricgym")

    raw = yaml.safe_load((env.cwd / ".fabricgym/fabricgym.yaml").read_text())
    assert raw["workspace"] == "."
    inst = installation.open()
    assert inst.rule == "cwd"
    assert inst.workspace == env.cwd.resolve()


def test_setup_twice_keeps_the_installation(env: Env) -> None:
    setup_home(env)
    ws = (env.tmp / "ws").resolve()
    write(ws / "fabric/profiles/a.yaml", "name: mine\n")
    write(ws / "fabric/specs/x.yaml", "mine\n")

    report = installation.setup(bootstrap_dir=env.home_bootstrap)

    assert report.workspace == ws
    assert (ws / "fabric/profiles/a.yaml").read_text() == "name: mine\n"
    assert (ws / "fabric/specs/x.yaml").read_text() == "mine\n"
    assert report.refresh.kept_modified == ["fabric/profiles/a.yaml"]
    assert read_record(env.home_bootstrap).workspace == str(ws)


def test_setup_refuses_a_different_dir(env: Env) -> None:
    setup_home(env)
    other = env.tmp / "elsewhere"
    with pytest.raises(installation.InstallationError, match="moving a workspace is not supported"):
        installation.setup(workspace=other, bootstrap_dir=env.home_bootstrap)
    assert not other.exists()


def test_wizard_answers_go_to_workspace_config_local(env: Env) -> None:
    setup_home(
        env,
        answers={
            "workload_defaults.repetitions": "3",
            "containerlab.cleanup_after_run": "no",
            "hosts": "switch-1",
            "hosts.user": "admin",
        },
    )

    local = yaml.safe_load((env.tmp / "ws/config/fabricgym.local.yaml").read_text())
    assert local == {
        "config_version": 1,
        "workload_defaults": {"repetitions": 3},
        "containerlab": {"cleanup_after_run": False},
        "hosts": {"switch-1": {"user": "admin"}},
    }
    names = sorted(p.name for p in env.home_bootstrap.iterdir())
    assert names == ["fabricgym.yaml", "lock", "record.lock"]


def test_a_changed_answer_is_written_and_the_rest_kept(env: Env) -> None:
    setup_home(
        env, answers={"workload_defaults.repetitions": "3", "workload_defaults.quiet": "yes"}
    )
    report = setup_home(
        env, answers={"workload_defaults.repetitions": "4", "workload_defaults.quiet": "yes"}
    )

    text = (env.tmp / "ws/config/fabricgym.local.yaml").read_text()
    assert text.startswith(wizard._HEADER)
    assert yaml.safe_load(text)["workload_defaults"] == {"repetitions": 4, "quiet": True}
    assert report.settings_changed == {"workload_defaults.repetitions": ("3", "4")}


def test_settings_the_wizard_does_not_ask_survive_a_changed_answer(env: Env) -> None:
    setup_home(env, answers={"workload_defaults.repetitions": "3"})
    local = env.tmp / "ws/config/fabricgym.local.yaml"
    local.write_text(local.read_text() + "telemetry:\n  scrape_interval: 7\n")

    setup_home(env, answers={"workload_defaults.repetitions": "4"})

    data = yaml.safe_load(local.read_text())
    assert data["telemetry"] == {"scrape_interval": 7}
    assert data["workload_defaults"]["repetitions"] == 4


def test_a_changed_host_replaces_the_offered_host_and_keeps_the_others(env: Env) -> None:
    setup_home(env, answers={"hosts": "a", "hosts.user": "u"})
    local = env.tmp / "ws/config/fabricgym.local.yaml"
    data = yaml.safe_load(local.read_text())
    data["hosts"] = {"a": {"user": "u"}, "b": {"user": "v"}}
    local.write_text(wizard._HEADER + yaml.safe_dump(data, sort_keys=False))

    setup_home(env, answers={"hosts": "c", "hosts.user": "w"})

    assert yaml.safe_load(local.read_text())["hosts"] == {"c": {"user": "w"}, "b": {"user": "v"}}


def _two_hosts(env: Env) -> Path:
    setup_home(env, answers={"hosts": "a", "hosts.user": "u"})
    local = env.tmp / "ws/config/fabricgym.local.yaml"
    data = yaml.safe_load(local.read_text())
    data["hosts"] = {"a": {"user": "u", "key_file": "/k"}, "b": {"user": "v"}}
    local.write_text(wizard._HEADER + yaml.safe_dump(data, sort_keys=False))
    return local


def test_a_changed_ssh_user_keeps_the_hosts_other_fields(env: Env) -> None:
    local = _two_hosts(env)

    setup_home(env, answers={"hosts": "a", "hosts.user": "w"})

    assert yaml.safe_load(local.read_text())["hosts"] == {
        "a": {"user": "w", "key_file": "/k"},
        "b": {"user": "v"},
    }


def test_a_changed_host_drops_the_replaced_entrys_other_fields(env: Env) -> None:
    local = _two_hosts(env)

    setup_home(env, answers={"hosts": "c", "hosts.user": "u"})

    assert yaml.safe_load(local.read_text())["hosts"] == {"c": {"user": "u"}, "b": {"user": "v"}}


def test_no_answers_never_change_the_local_settings(env: Env) -> None:
    setup_home(env, answers={"workload_defaults.repetitions": "3"})
    local = env.tmp / "ws/config/fabricgym.local.yaml"
    before = local.read_bytes()

    assert setup_home(env).settings_changed == {}
    assert local.read_bytes() == before


def test_a_dry_run_reports_a_changed_answer_and_writes_nothing(env: Env) -> None:
    setup_home(env, answers={"workload_defaults.repetitions": "3"})
    local = env.tmp / "ws/config/fabricgym.local.yaml"
    before = local.read_bytes()

    report = setup_home(env, answers={"workload_defaults.repetitions": "4"}, dry_run=True)

    assert report.settings_changed == {"workload_defaults.repetitions": ("3", "4")}
    assert local.read_bytes() == before


def test_a_changed_results_root_makes_its_directories(env: Env) -> None:
    setup_home(env)
    elsewhere = env.tmp / "elsewhere"

    setup_home(env, answers={"results.base_dir": str(elsewhere)})

    assert all((elsewhere / d).is_dir() for d in ("runs", "reports", "experiments"))


def test_unknown_or_malformed_answer_is_refused_before_writing(env: Env) -> None:
    with pytest.raises(installation.InstallationError, match="no-such.key"):
        setup_home(env, answers={"no-such.key": "1"})
    with pytest.raises(installation.InstallationError, match="workload_defaults.repetitions"):
        setup_home(env, answers={"workload_defaults.repetitions": "many"})
    assert not env.home_bootstrap.exists()
    assert not (env.tmp / "ws").exists()


def test_fresh_local_settings_pin_only_answers_that_differ_from_the_default(env: Env) -> None:
    setup_home(
        env,
        answers={
            "results.base_dir": "results",
            "workload_defaults.message_sizes_mb": "256.0",
            "workload_defaults.repetitions": "2",
            "hosts.user": "admin",
        },
    )
    local = yaml.safe_load((env.tmp / "ws/config/fabricgym.local.yaml").read_text())
    assert local == {"config_version": 1, "workload_defaults": {"repetitions": 2}}


def test_open_refreshes_after_upgrade_and_records_version(env: Env, notices: list[Notice]) -> None:
    setup_home(env)
    ws = (env.tmp / "ws").resolve()
    write(env.src / "fabric/profiles/a.yaml", "name: a2\n")
    write(env.src / "fabric/profiles/b.yaml", "name: b\n")
    env.versions["fabricgym"] = "0.17.0"

    inst = installation.open()

    assert inst.rule == "home"
    assert (ws / "fabric/profiles/a.yaml").read_text() == "name: a2\n"
    assert (ws / "fabric/profiles/b.yaml").read_text() == "name: b\n"
    assert inst.record.fabricgym.version == "0.17.0"
    record = read_record(env.home_bootstrap)
    assert record.fabricgym.version == "0.17.0"
    assert record.files["fabric/profiles/b.yaml"] == file_hash(env.src / "fabric/profiles/b.yaml")
    assert [n.message for n in notices if n.kind == "refresh"] == [
        "refreshed the workspace's shipped files: 1 added, 1 updated, 0 removed"
    ]


def test_open_with_nothing_changed_takes_no_lock(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    setup_home(env)

    def no_lock(*args: object) -> None:
        raise AssertionError("open() took a lock with nothing to do")

    monkeypatch.setattr(reconcile, "InstallLock", no_lock)
    inst = installation.open()
    assert inst.record.fabricgym.version == "0.16.0"


def test_open_refuses_an_older_wheel(env: Env) -> None:
    setup_home(env)
    env.versions["fabricgym"] = "0.15.0"
    with pytest.raises(installation.InstallationTooOldError) as err:
        installation.open()
    assert str(err.value) == (
        "This installation was set up by fabricgym 0.16.0; this is 0.15.0. "
        "Upgrade fabricgym, or use another installation."
    )


def test_open_warns_for_an_older_editable_install(env: Env, notices: list[Notice]) -> None:
    setup_home(env)
    env.versions["fabricgym"] = "0.15.0"
    env.editable["fabricgym"] = True

    installation.open()

    assert [n.message for n in notices if n.kind == "version-warning"] == [
        "WARNING: this is fabricgym 0.15.0 but the installation was set up by 0.16.0; "
        "behavior that looks wrong may come from that"
    ]
    assert read_record(env.home_bootstrap).fabricgym.version == "0.16.0"


def test_open_with_run_lock_defers_refresh_with_notice(env: Env, notices: list[Notice]) -> None:
    setup_home(env)
    ws = (env.tmp / "ws").resolve()
    write(env.src / "fabric/profiles/a.yaml", "name: a2\n")
    env.versions["fabricgym"] = "0.17.0"

    with RunLock(env.home_bootstrap, "run-42"), InstallLock(env.home_bootstrap).shared():
        inst = installation.open()

    assert [n.message for n in notices if n.kind == "refresh-deferred"] == [
        "refresh deferred, run run-42 in progress"
    ]
    assert (ws / "fabric/profiles/a.yaml").read_text() == "name: a\n"
    assert inst.record.fabricgym.version == "0.16.0"
    assert read_record(env.home_bootstrap).fabricgym.version == "0.16.0"


def test_open_in_a_run_s_child_skips_the_refresh(
    env: Env, notices: list[Notice], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process the run started is part of it: no refresh, so no lock to wait for."""
    setup_home(env)
    write(env.src / "fabric/profiles/a.yaml", "name: a2\n")
    env.versions["fabricgym"] = "0.17.0"
    monkeypatch.setenv(PINNED_ENV, "0.17.0")

    with RunLock(env.home_bootstrap, "run-42"), InstallLock(env.home_bootstrap).shared():
        inst = installation.open()

    assert [n for n in notices if n.kind == "refresh-deferred"] == []
    assert inst.record.fabricgym.version == "0.16.0"
    assert read_record(env.home_bootstrap).fabricgym.version == "0.16.0"


def test_open_in_a_run_s_child_on_another_version_fails(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup_home(env)
    env.versions["fabricgym"] = "0.17.0"
    monkeypatch.setenv(PINNED_ENV, "0.16.0")

    with pytest.raises(VersionChangedError) as exc:
        installation.open()
    assert str(exc.value) == (
        "fabricgym was upgraded during this run (0.16.0 to 0.17.0); stopping. "
        "Re-run to continue on the new version."
    )
    with pytest.raises(VersionChangedError):
        installation_api._reset_current_cache()
        installation.current()


def _locks_free(bootstrap: Path) -> bool:
    lock = InstallLock(bootstrap)
    free = RunLock(bootstrap).holder() is None and lock.try_exclusive()
    lock.release()
    return free


def test_held_for_run_takes_both_locks(env: Env) -> None:
    setup_home(env)
    inst = installation.open()
    with installation_api.held_for_run(inst, "run-1"):
        assert RunLock(env.home_bootstrap).holder() == "run-1"
        assert not InstallLock(env.home_bootstrap).try_exclusive()
        with pytest.raises(RunInProgressError, match="Run run-1 is in progress"):
            with installation_api.held_for_run(inst, "run-2"):  # even in this process
                pass
    assert _locks_free(env.home_bootstrap)


def test_a_run_waiting_for_setup_says_so_then_waits(env: Env, notices: list[Notice]) -> None:
    setup_home(env)
    inst = installation.open()
    notices.clear()
    setup_lock = InstallLock(env.home_bootstrap)
    assert setup_lock.try_exclusive()  # setup (or a refresh) holds it
    entered = threading.Event()

    def run() -> None:
        with installation_api.held_for_run(inst, "run-1"):
            entered.set()

    thread = threading.Thread(target=run)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not notices and time.monotonic() < deadline:
            time.sleep(0.01)
        assert notices == [
            Notice("run-waiting", "waiting for fabricgym setup (or a refresh) to finish")
        ]
        assert not entered.is_set()
    finally:
        setup_lock.release()
        thread.join(5)
    assert entered.is_set()


def test_a_run_that_need_not_wait_says_nothing(env: Env, notices: list[Notice]) -> None:
    setup_home(env)
    inst = installation.open()
    notices.clear()
    with installation_api.held_for_run(inst, "run-1"):
        pass
    assert notices == []


def test_held_for_run_in_a_run_s_child_takes_no_lock(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup_home(env)
    inst = installation.open()
    with RunLock(env.home_bootstrap, "run-1"), InstallLock(env.home_bootstrap).shared():
        monkeypatch.setenv(PINNED_ENV, "0.16.0")  # inherited from the run that started us
        with installation_api.held_for_run(inst, "run-3"):
            assert RunLock(env.home_bootstrap).holder() == "run-1"
        assert os.environ[PINNED_ENV] == "0.16.0"


@pytest.mark.parametrize("raised", [RuntimeError("boom"), KeyboardInterrupt()])
def test_held_for_run_releases_both_locks_when_the_body_raises(
    env: Env, raised: BaseException
) -> None:
    setup_home(env)
    inst = installation.open()
    with pytest.raises(type(raised)):
        with installation_api.held_for_run(inst, "run-1"):
            raise raised
    assert _locks_free(env.home_bootstrap)
    assert PINNED_ENV not in os.environ


def test_held_for_run_exports_the_pin_and_bootstrap_dir_and_restores_them(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fabricgym._version

    setup_home(env)
    inst = installation.open()
    monkeypatch.setenv("FABRICGYM_BOOTSTRAP_DIR", "elsewhere")
    monkeypatch.setattr(fabricgym._version, "__version__", "0.16.0")  # the loaded code
    with installation_api.held_for_run(inst, "run-1"):
        env.versions["fabricgym"] = "0.17.0"  # upgraded underneath the run
        monkeypatch.setattr(fabricgym._version, "__version__", "0.17.0")
        expected = {
            "FABRICGYM_BOOTSTRAP_DIR": str(env.home_bootstrap.resolve()),
            PINNED_ENV: "0.16.0",
        }
        assert {k: os.environ[k] for k in expected} == expected
        assert installation_api.run_env(inst) == expected
        assert installation.current() is inst  # no second lookup under the pin
    assert os.environ["FABRICGYM_BOOTSTRAP_DIR"] == "elsewhere"
    assert PINNED_ENV not in os.environ


def test_run_env_outside_a_run_uses_the_loaded_version(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fabricgym._version

    installation.setup(workspace=env.cwd, bootstrap_dir=env.cwd / ".fabricgym")
    inst = installation.open()
    assert inst.rule == "cwd"
    monkeypatch.setattr(fabricgym._version, "__version__", "0.16.0")
    env.versions["fabricgym"] = "0.17.0"  # metadata already says newer: not what runs
    assert installation_api.run_env(inst) == {
        "FABRICGYM_BOOTSTRAP_DIR": str((env.cwd / ".fabricgym").resolve()),
        PINNED_ENV: "0.16.0",
    }


def test_a_waiting_refresh_defers_to_a_run_that_starts_meanwhile(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refresh B waits behind refresh A; a run starting in that wait is not waited for."""
    setup_home(env)
    bootstrap = env.home_bootstrap
    refresh_a = InstallLock(bootstrap)
    assert refresh_a.try_exclusive()
    got: list[str | None] = []
    # Each pass of B's wait looks for a run holder; these say what it last saw.
    looked, saw_run = threading.Event(), threading.Event()

    class WatchedRunLock(RunLock):
        def holder(self) -> str | None:
            found = super().holder()
            (saw_run if found is not None else looked).set()
            return found

    monkeypatch.setattr(reconcile, "RunLock", WatchedRunLock)

    def refresh_b() -> None:
        with reconcile.exclusive(bootstrap) as holder:
            got.append(holder)

    waiter = threading.Thread(target=refresh_b)
    waiter.start()
    run = RunLock(bootstrap)
    try:
        assert looked.wait(5), "B never found A holding the lock"
        assert not saw_run.is_set()
        run.acquire("run-9")
        assert saw_run.wait(5), "B never looked again and saw the run"
        refresh_a.release()
        with InstallLock(bootstrap).shared():  # the run's own shared lock
            waiter.join(5)
            assert not waiter.is_alive(), "the refresh waited for the whole run"
    finally:
        refresh_a.release()
        run.release()
        waiter.join(5)
    assert got == ["run-9"]


def test_verify_reports_rule_and_versions(env: Env) -> None:
    installation.setup(workspace=env.cwd, bootstrap_dir=env.cwd / ".fabricgym")
    env.plugins.append(
        SetupComponent(name="demo-plugin", check=lambda ctx: [f"needs a thing in {ctx.workspace}"])
    )
    env.versions["demo-plugin"] = "1.0.0"
    inst = installation.open()

    report = installation.verify(inst)

    assert report.rule == "cwd"
    assert report.bootstrap_dir == inst.bootstrap_dir
    assert report.workspace == env.cwd.resolve()
    assert report.settings_file == env.cwd.resolve() / "config/fabricgym.local.yaml"
    core, demo = report.components
    assert (core.name, core.recorded, core.installed) == ("fabricgym", "0.16.0", "0.16.0")
    assert (demo.name, demo.recorded, demo.installed) == ("demo-plugin", "1.0.0", "1.0.0")
    assert demo.problems == (f"needs a thing in {env.cwd.resolve()}",)


def test_old_fabric_local_yaml_is_moved_to_labs_yaml_with_notice(
    env: Env, notices: list[Notice]
) -> None:
    setup_home(env)
    ws = (env.tmp / "ws").resolve()
    (ws / "config/labs.yaml").unlink()
    old = write(ws / "fabric/fabric.local.yaml", "lab_dirs: []  # mine\n")

    installation.open()

    assert not old.exists()
    assert (ws / "config/labs.yaml").read_text() == "lab_dirs: []  # mine\n"
    assert [n.message for n in notices if n.kind == "labs-moved"] == [
        f"moved the lab-dirs file {old} to {ws / 'config/labs.yaml'}; "
        "it is read only at the new path from now on"
    ]


def test_old_fabric_local_yaml_beside_labs_yaml_is_left_with_notice(
    env: Env, notices: list[Notice]
) -> None:
    setup_home(env)
    ws = (env.tmp / "ws").resolve()
    old = write(ws / "fabric/fabric.local.yaml", "lab_dirs: []  # old\n")
    labs = (ws / "config/labs.yaml").read_text()

    installation.open()

    assert old.read_text() == "lab_dirs: []  # old\n"
    assert (ws / "config/labs.yaml").read_text() == labs
    assert [n.message for n in notices if n.kind == "labs-ignored"] == [
        f"{old} is ignored: the lab-dirs file is now {ws / 'config/labs.yaml'}; "
        "move what you still need there and delete the old file"
    ]


def test_new_shipped_file_named_like_a_lab_file_is_skipped(env: Env) -> None:
    setup_home(env)
    ws = (env.tmp / "ws").resolve()
    lab = env.tmp / "lab"
    write(lab / "fabric/profiles/b.yaml", "name: the lab's\n")
    write(ws / "config/labs.yaml", f"lab_dirs:\n  - {lab}\n")
    write(env.src / "fabric/profiles/b.yaml", "name: b\n")
    env.versions["fabricgym"] = "0.17.0"

    report = installation.refresh(installation.open(refresh=False))

    assert not (ws / "fabric/profiles/b.yaml").exists()
    assert report.skipped_collisions == [
        ("fabric/profiles/b.yaml", str(lab / "fabric/profiles/b.yaml"))
    ]


def test_outside_home_warning_text_is_exact(env: Env) -> None:
    bootstrap = env.tmp / "dir" / ".fabricgym"
    report = installation.setup(workspace=env.tmp / "ws", bootstrap_dir=bootstrap)
    parent = bootstrap.parent
    assert report.warning == (
        f"WARNING: this installation's bootstrap directory is {bootstrap}.\n"
        f"FabricGym finds it only when run from {parent}, or when\n"
        f"FABRICGYM_BOOTSTRAP_DIR={bootstrap} is set. There is no other search."
    )


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")
def test_read_only_workspace_warns_and_continues(env: Env, notices: list[Notice]) -> None:
    setup_home(env)
    ws = (env.tmp / "ws").resolve()
    write(env.src / "fabric/profiles/a.yaml", "name: a2\n")
    env.versions["fabricgym"] = "0.17.0"
    profiles = ws / "fabric/profiles"
    profiles.chmod(0o555)
    try:
        inst = installation.open()
        with pytest.raises(PermissionError):
            installation.setup(bootstrap_dir=env.home_bootstrap)
    finally:
        profiles.chmod(0o755)

    assert inst.workspace == ws
    assert inst.record.fabricgym.version == "0.16.0"
    assert (ws / "fabric/profiles/a.yaml").read_text() == "name: a\n"
    (warning,) = [n.message for n in notices if n.kind == "refresh-failed"]
    assert warning.startswith(f"could not refresh the workspace {ws} (")
    assert warning.endswith("); continuing with it as it is")


def test_gitignore_contents_are_exact(env: Env) -> None:
    setup_home(env)
    assert (env.tmp / "ws/.gitignore").read_text() == (
        "results/\nconfig/*.local.*\n!config/*.local.*.example\nconfig/labs.yaml\n"
        "telemetry/gnmic.yaml\ntelemetry/prometheus/scrape.d/\n"
    )


def test_existing_gitignore_is_kept(env: Env) -> None:
    write(env.tmp / "ws/.gitignore", "mine/\n")
    report = setup_home(env)
    assert (env.tmp / "ws/.gitignore").read_text() == "mine/\n"
    assert env.tmp.resolve() / "ws/.gitignore" not in report.created


def test_setup_questions_default_to_current_answers(env: Env) -> None:
    keys = [
        "hosts",
        "hosts.user",
        "results.base_dir",
        "containerlab.cleanup_after_run",
        "workload_defaults.message_sizes_mb",
        "workload_defaults.repetitions",
        "workload_defaults.quiet",
    ]
    fresh = installation.setup_questions()
    assert [q.key for q in fresh] == keys
    assert {q.key: q.default for q in fresh}["workload_defaults.repetitions"] == "1"

    setup_home(
        env,
        answers={
            "workload_defaults.repetitions": "5",
            "workload_defaults.message_sizes_mb": "256, 1024",
            "workload_defaults.quiet": "yes",
            "hosts": "switch-1",
            "hosts.user": "admin",
        },
    )
    defaults = {q.key: q.default for q in installation.setup_questions(installation.open())}

    assert defaults["workload_defaults.repetitions"] == "5"
    assert defaults["workload_defaults.message_sizes_mb"] == "256,1024"
    assert defaults["workload_defaults.quiet"] == "yes"
    assert defaults["containerlab.cleanup_after_run"] == "yes"
    assert (defaults["hosts"], defaults["hosts.user"]) == ("switch-1", "admin")


def test_a_given_bootstrap_dir_leaves_a_new_workspace_at_home_fabricgym(env: Env) -> None:
    portable = env.cwd / ".fabricgym"
    home_ws = (env.home / "fabricgym").resolve()

    assert installation_api.setup_locations(bootstrap_dir=portable)[1] == home_ws
    report = installation.setup(bootstrap_dir=portable)

    assert report.workspace == home_ws
    assert read_record(portable).workspace == str(home_ws)
    assert not (env.cwd / "config").exists()


def test_a_bootstrap_dir_from_the_env_leaves_a_new_workspace_at_home_fabricgym(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = env.tmp / "other" / ".fabricgym"
    home_ws = (env.home / "fabricgym").resolve()
    monkeypatch.setenv(BOOTSTRAP_ENV, str(other))

    assert installation_api.setup_locations()[:2] == (other, home_ws)
    assert installation.setup().workspace == home_ws
    assert read_record(other).workspace == str(home_ws)
    assert not (other.parent / "config").exists()


def test_the_home_bootstrap_dir_keeps_the_home_workspace(env: Env) -> None:
    home_ws = (env.home / "fabricgym").resolve()

    assert installation_api.setup_locations(bootstrap_dir=env.home_bootstrap)[1] == home_ws
    assert installation_api.setup_locations()[1] == home_ws
    assert installation.setup(bootstrap_dir=env.home_bootstrap).workspace == home_ws


def test_an_existing_installation_keeps_its_recorded_workspace(env: Env) -> None:
    portable = env.cwd / ".fabricgym"
    installation.setup(workspace=env.tmp / "ws", bootstrap_dir=portable)

    assert installation_api.setup_locations(bootstrap_dir=portable)[1:] == (
        (env.tmp / "ws").resolve(),
        True,
    )


def test_the_ssh_user_question_depends_on_the_host() -> None:
    by_key = {q.key: q for q in installation.setup_questions()}
    user = by_key["hosts.user"]

    assert user.depends_on == "hosts"
    assert not user.applies({})
    assert not user.applies({"hosts": "  "})
    assert user.applies({"hosts": "switch-1"})
    assert all(q.applies({}) for q in by_key.values() if q.depends_on is None)


def test_current_defaults_keep_the_dependency(env: Env) -> None:
    setup_home(env, answers={"hosts": "switch-1", "hosts.user": "admin"})

    by_key = {q.key: q for q in installation.setup_questions(installation.open())}

    assert by_key["hosts.user"].depends_on == "hosts"


def test_open_installs_a_plugin_missing_from_the_record(env: Env) -> None:
    setup_home(env)
    ws = (env.tmp / "ws").resolve()
    recipe = write(env.tmp / "plugin-src/recipe.yaml", "steps: []\n")
    ran: list[Path] = []
    env.plugins.append(
        plugin(
            "demo-plugin",
            {"fabric/recipes/demo.yaml": recipe},
            install=lambda ctx: ran.append(ctx.workspace),
        )
    )
    env.versions["demo-plugin"] = "1.0.0"

    inst = installation.open()

    assert ran == [ws]
    assert (ws / "fabric/recipes/demo.yaml").read_text() == "steps: []\n"
    rec = inst.record.plugins["demo-plugin"]
    assert (rec.version, rec.pending) == ("1.0.0", False)
    recorded = read_record(env.home_bootstrap)
    assert recorded.plugins["demo-plugin"].files == {"fabric/recipes/demo.yaml": file_hash(recipe)}
    assert "fabric/recipes/demo.yaml" not in recorded.files


def test_open_retries_a_pending_plugin(env: Env, notices: list[Notice]) -> None:
    setup_home(env)
    attempts: list[int] = []

    def flaky(ctx: SetupContext) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("index unreachable")

    env.plugins.append(plugin("demo-plugin", install=flaky))
    env.versions["demo-plugin"] = "1.0.0"

    first = installation.open()
    assert first.record.plugins["demo-plugin"].pending is True
    assert [n.message for n in notices if n.kind == "install-failed"] == [
        "demo-plugin install failed: index unreachable"
    ]
    assert read_record(env.home_bootstrap).plugins["demo-plugin"].pending is True

    second = installation.open()
    assert second.record.plugins["demo-plugin"].pending is False
    assert len(attempts) == 2
    installation.open()
    assert len(attempts) == 2


def test_core_refresh_keeps_plugin_files(env: Env) -> None:
    recipe = write(env.tmp / "plugin-src/recipe.yaml", "steps: []\n")
    env.plugins.append(plugin("demo-plugin", {"fabric/recipes/demo.yaml": recipe}))
    env.versions["demo-plugin"] = "1.0.0"
    setup_home(env)
    ws = (env.tmp / "ws").resolve()
    write(env.src / "fabric/profiles/a.yaml", "name: a2\n")
    env.versions["fabricgym"] = "0.17.0"

    installation.open()

    assert (ws / "fabric/recipes/demo.yaml").is_file()
    plugin_files = read_record(env.home_bootstrap).plugins["demo-plugin"].files
    assert "fabric/recipes/demo.yaml" in plugin_files


def test_a_plugin_that_fails_to_load_keeps_its_files(env: Env) -> None:
    recipe = write(env.tmp / "plugin-src/recipe.yaml", "steps: []\n")
    env.plugins.append(plugin("demo-plugin", {"fabric/recipes/demo.yaml": recipe}))
    env.versions["demo-plugin"] = "1.0.0"
    setup_home(env)
    ws = (env.tmp / "ws").resolve()
    env.plugins.clear()  # its entry point no longer loads
    write(env.src / "fabric/profiles/a.yaml", "name: a2\n")
    env.versions["fabricgym"] = "0.17.0"

    installation.open()

    assert (ws / "fabric/recipes/demo.yaml").is_file()
    record = read_record(env.home_bootstrap)
    assert record.fabricgym.version == "0.17.0"
    assert record.plugins["demo-plugin"].files == {"fabric/recipes/demo.yaml": file_hash(recipe)}


def heavy(name: str, init: Callable[[SetupContext], None]) -> SetupComponent:
    return SetupComponent(name=name, initialize=init, title="acme")


def decline(ctx: SetupContext) -> None:
    raise InitializeDeclined("unsupported platform")


def test_setup_runs_initialize_and_records_it(env: Env, notices: list[Notice]) -> None:
    ran: list[Path] = []
    env.plugins.append(heavy("demo-plugin", lambda ctx: ran.append(ctx.state_dir)))
    env.versions["demo-plugin"] = "1.0.0"

    setup_home(env)

    assert ran == [env.home_bootstrap / "plugins/demo-plugin"]
    assert read_record(env.home_bootstrap).plugins["demo-plugin"].initialized is True
    installation.open()
    assert [n for n in notices if n.kind == "not-initialized"] == []


def test_open_notices_a_plugin_not_initialized_but_not_one_that_declined(
    env: Env, notices: list[Notice]
) -> None:
    setup_home(env)
    env.plugins += [heavy("demo-plugin", lambda ctx: None), heavy("other-plugin", decline)]
    env.versions.update({"demo-plugin": "1.0.0", "other-plugin": "1.0.0"})
    with pytest.raises(installation.InstallationError, match="unsupported platform"):
        installation.ensure_initialized(installation.open(refresh=True), "other-plugin")
    notices.clear()

    installation.open()

    assert [n.message for n in notices if n.kind == "not-initialized"] == [
        'acme plugin not initialized, run "fabricgym setup" to initialize it'
    ]
    record = read_record(env.home_bootstrap)
    assert record.plugins["demo-plugin"].initialized is False
    assert record.plugins["other-plugin"].note == "unsupported platform"


def test_ensure_initialized_announces_runs_and_records(env: Env, notices: list[Notice]) -> None:
    setup_home(env)
    ran: list[int] = []
    env.plugins.append(heavy("demo-plugin", lambda ctx: ran.append(1)))
    env.versions["demo-plugin"] = "1.0.0"
    inst = installation.open()

    installation.ensure_initialized(inst, "demo-plugin")
    installation.ensure_initialized(inst, "demo-plugin")

    assert ran == [1]
    assert [n.message for n in notices if n.kind == "initializing"] == [
        "acme plugin was not initialized, doing it now"
    ]
    assert read_record(env.home_bootstrap).plugins["demo-plugin"].initialized is True


def failing_initialize(ctx: SetupContext) -> None:
    raise RuntimeError("boom")


def test_a_failing_initialize_is_an_installation_error_naming_the_plugin(env: Env) -> None:
    env.plugins.append(SetupComponent(name="fake-a", initialize=failing_initialize))
    env.versions["fake-a"] = "1.0.0"

    with pytest.raises(
        installation.InstallationError, match=r"^Plugin fake-a: initialize failed: boom$"
    ):
        setup_home(env)

    assert read_record(env.home_bootstrap).plugins["fake-a"].initialized is False


def test_a_failing_initialize_still_initializes_the_other_plugins(env: Env) -> None:
    ran: list[int] = []
    env.plugins.append(SetupComponent(name="fake-a", initialize=failing_initialize))
    env.plugins.append(SetupComponent(name="fake-b", initialize=lambda ctx: ran.append(1)))
    env.versions["fake-a"] = env.versions["fake-b"] = "1.0.0"

    with pytest.raises(installation.PluginInitializeFailed) as caught:
        setup_home(env)

    assert ran == [1]
    plugins = read_record(env.home_bootstrap).plugins
    assert plugins["fake-a"].initialized is False
    assert plugins["fake-b"].initialized is True
    assert dict(caught.value.failures) == {"fake-a": "boom"}


def test_a_failing_initialize_carries_the_report_of_the_installation_made(env: Env) -> None:
    env.plugins.append(SetupComponent(name="fake-a", initialize=failing_initialize))
    env.plugins.append(SetupComponent(name="fake-b", initialize=failing_initialize))
    env.versions["fake-a"] = env.versions["fake-b"] = "1.0.0"

    with pytest.raises(installation.PluginInitializeFailed) as caught:
        setup_home(env)

    assert isinstance(caught.value, installation.InstallationError)
    assert str(caught.value) == (
        "Plugin fake-a: initialize failed: boom\nPlugin fake-b: initialize failed: boom"
    )
    report = caught.value.report
    assert report.bootstrap_dir == env.home_bootstrap
    assert env.home_bootstrap / "fabricgym.yaml" in report.created


def test_setup_announces_a_plugin_initialize_before_it_runs(
    env: Env, notices: list[Notice]
) -> None:
    at_start: list[str] = []
    env.plugins.append(
        SetupComponent(
            name="fake-a",
            initialize=lambda ctx: at_start.extend(n.message for n in notices),
        )
    )
    env.versions["fake-a"] = "1.0.0"

    setup_home(env)

    assert [m for m in at_start if "initializ" in m] == [
        "fake-a plugin initializing, this may take a while"
    ]


def test_setup_does_not_announce_an_initialized_plugin(env: Env, notices: list[Notice]) -> None:
    env.plugins.append(SetupComponent(name="fake-a", initialize=lambda ctx: None))
    env.versions["fake-a"] = "1.0.0"
    setup_home(env)
    notices.clear()

    setup_home(env)

    assert not any("initializing" in n.message for n in notices)


def test_first_use_keeps_its_own_notice(env: Env, notices: list[Notice]) -> None:
    setup_home(env)
    env.plugins.append(SetupComponent(name="fake-a", initialize=lambda ctx: None))
    env.versions["fake-a"] = "1.0.0"
    installation.setup(workspace=env.tmp / "ws", bootstrap_dir=env.home_bootstrap, initialize=False)
    notices.clear()

    installation.ensure_initialized(installation.open(refresh=True), "fake-a")

    messages = [n.message for n in notices]
    assert "fake-a plugin was not initialized, doing it now" in messages
    assert not any("initializing" in m for m in messages)


def test_setup_can_skip_initialize_and_records_the_plugin_not_initialized(env: Env) -> None:
    ran: list[Path] = []
    env.plugins.append(heavy("demo-plugin", lambda ctx: ran.append(ctx.state_dir)))
    env.versions["demo-plugin"] = "1.0.0"

    installation.setup(workspace=env.tmp / "ws", bootstrap_dir=env.home_bootstrap, initialize=False)

    assert ran == []
    record = read_record(env.home_bootstrap).plugins["demo-plugin"]
    assert (record.initialized, record.pending) == (False, False)


def test_setup_reports_a_declined_initialize(env: Env) -> None:
    env.plugins.append(heavy("demo-plugin", decline))
    env.versions["demo-plugin"] = "1.0.0"

    report = setup_home(env)

    assert report.declined == {"demo-plugin": "unsupported platform"}
    assert read_record(env.home_bootstrap).plugins["demo-plugin"].note == "unsupported platform"


def test_ensure_initialized_raises_with_the_decline_reason(env: Env) -> None:
    setup_home(env)
    env.plugins.append(heavy("demo-plugin", decline))
    env.versions["demo-plugin"] = "1.0.0"
    inst = installation.open()

    with pytest.raises(installation.InstallationError, match="unsupported platform"):
        installation.ensure_initialized(inst, "demo-plugin")
    rec = read_record(env.home_bootstrap).plugins["demo-plugin"]
    assert (rec.initialized, rec.note) == (False, "unsupported platform")


def test_editable_open_refreshes_when_the_payload_fingerprint_changes(env: Env) -> None:
    env.editable["fabricgym"] = True
    setup_home(env)
    ws = (env.tmp / "ws").resolve()
    before = read_record(env.home_bootstrap).fabricgym.fingerprint
    assert before == fingerprint(shipped_files(PayloadSource(env.src, "tree")))
    write(env.src / "fabric/profiles/a.yaml", "name: edited in the clone\n")

    inst = installation.open()

    assert (ws / "fabric/profiles/a.yaml").read_text() == "name: edited in the clone\n"
    assert inst.record.fabricgym.version == "0.16.0"
    assert inst.record.fabricgym.fingerprint == fingerprint(
        shipped_files(PayloadSource(env.src, "tree"))
    )
    assert inst.record.fabricgym.fingerprint != before


def test_refresh_dry_run_writes_nothing(env: Env) -> None:
    setup_home(env)
    ws = (env.tmp / "ws").resolve()
    write(env.src / "fabric/profiles/a.yaml", "name: a2\n")
    env.versions["fabricgym"] = "0.17.0"
    record_text = (env.home_bootstrap / "fabricgym.yaml").read_text()

    report = installation.refresh(installation.open(refresh=False), dry_run=True)

    assert report.updated == ["fabric/profiles/a.yaml"]
    assert (ws / "fabric/profiles/a.yaml").read_text() == "name: a\n"
    assert (env.home_bootstrap / "fabricgym.yaml").read_text() == record_text


def test_setup_dry_run_writes_nothing(env: Env) -> None:
    report = setup_home(env, dry_run=True)
    assert not env.home_bootstrap.exists()
    assert not (env.tmp / "ws").exists()
    assert "fabric/profiles/a.yaml" in report.refresh.added
    assert (env.tmp / "ws").absolute() / "config/labs.yaml" in report.created


# Two processes: spawned children rebuild the test's fakes from these arguments.


def _slow_plugin(counter: Path) -> SetupComponent:
    def install(ctx: SetupContext) -> None:
        with counter.open("a") as handle:
            handle.write(f"{os.getpid()}\n")
        time.sleep(0.5)

    return SetupComponent(name="slow-plugin", install=install)


def _open_in_child(bootstrap: str, src: str, counter: str) -> None:
    versions = {"fabricgym": "0.16.0", "slow-plugin": "2.0.0"}
    components.installed_version = versions.__getitem__  # type: ignore[assignment]
    core, slow = core_from(Path(src)), _slow_plugin(Path(counter))
    reconcile.discover_components = lambda problems=None: [core, slow]  # type: ignore[assignment]
    reconcile.editable = lambda name: False  # type: ignore[assignment]
    installation.open(bootstrap_dir=Path(bootstrap))


def test_two_processes_after_an_upgrade_refresh_once(env: Env) -> None:
    counter = env.tmp / "installs.txt"
    env.plugins.append(_slow_plugin(counter))
    env.versions["slow-plugin"] = "1.0.0"
    setup_home(env)
    assert len(counter.read_text().splitlines()) == 1

    ctx = multiprocessing.get_context("spawn")
    args = (str(env.home_bootstrap), str(env.src), str(counter))
    procs = [ctx.Process(target=_open_in_child, args=args) for _ in range(2)]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(30)
        assert proc.exitcode == 0

    assert len(counter.read_text().splitlines()) == 2
    assert read_record(env.home_bootstrap).plugins["slow-plugin"].version == "2.0.0"


# ensure_initialized across processes: a run holding the shared lock, and two at once.


def _slow_init(counter: Path) -> SetupComponent:
    def init(ctx: SetupContext) -> None:
        with counter.open("a") as handle:
            handle.write(f"{os.getpid()}\n")
        time.sleep(0.5)

    return SetupComponent(name="slow-init", initialize=init, title="slow")


def _fakes_in_child(src: str, counter: str) -> None:
    versions = {"fabricgym": "0.16.0", "slow-init": "1.0.0"}
    components.installed_version = versions.__getitem__  # type: ignore[assignment]
    core, slow = core_from(Path(src)), _slow_init(Path(counter))
    reconcile.discover_components = lambda problems=None: [core, slow]  # type: ignore[assignment]
    reconcile.editable = lambda name: False  # type: ignore[assignment]


def _ensure_in_child(bootstrap: str, src: str, counter: str) -> None:
    _fakes_in_child(src, counter)
    installation.ensure_initialized(installation.open(bootstrap_dir=Path(bootstrap)), "slow-init")


def _hold_shared_in_child(bootstrap: str, ready: str, release: str) -> None:
    with RunLock(Path(bootstrap), "run-7"), InstallLock(Path(bootstrap)).shared():
        Path(ready).touch()
        deadline = time.monotonic() + 30
        while not Path(release).exists() and time.monotonic() < deadline:
            time.sleep(0.01)


def _installed_not_initialized(env: Env, counter: Path) -> None:
    setup_home(env)
    env.plugins.append(_slow_init(counter))
    env.versions["slow-init"] = "1.0.0"
    installation.open()  # installs it; setup did not run, so it is not initialized
    assert read_record(env.home_bootstrap).plugins["slow-init"].initialized is False


def test_ensure_initialized_works_inside_the_run_s_own_process(env: Env) -> None:
    counter = env.tmp / "inits.txt"
    _installed_not_initialized(env, counter)
    inst = installation.open()
    with installation_api.held_for_run(inst, "run-8"):
        installation.ensure_initialized(inst, "slow-init")
    assert read_record(env.home_bootstrap).plugins["slow-init"].initialized is True
    assert len(counter.read_text().splitlines()) == 1


def test_ensure_initialized_works_while_a_run_holds_the_shared_lock(env: Env) -> None:
    counter = env.tmp / "inits.txt"
    _installed_not_initialized(env, counter)
    ready, release = env.tmp / "ready", env.tmp / "release"
    ctx = multiprocessing.get_context("spawn")
    holder = ctx.Process(
        target=_hold_shared_in_child, args=(str(env.home_bootstrap), str(ready), str(release))
    )
    holder.start()
    try:
        deadline = time.monotonic() + 30
        while not ready.exists():
            assert time.monotonic() < deadline and holder.is_alive()
            time.sleep(0.01)
        assert RunLock(env.home_bootstrap).holder() == "run-7"

        installation.ensure_initialized(installation.open(), "slow-init")

        assert read_record(env.home_bootstrap).plugins["slow-init"].initialized is True
    finally:
        release.touch()
        holder.join(30)
    assert holder.exitcode == 0
    assert len(counter.read_text().splitlines()) == 1


def test_two_concurrent_ensure_initialized_run_it_once(env: Env) -> None:
    counter = env.tmp / "inits.txt"
    _installed_not_initialized(env, counter)
    ctx = multiprocessing.get_context("spawn")
    args = (str(env.home_bootstrap), str(env.src), str(counter))
    procs = [ctx.Process(target=_ensure_in_child, args=args) for _ in range(2)]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(30)
        assert proc.exitcode == 0

    assert len(counter.read_text().splitlines()) == 1
    assert read_record(env.home_bootstrap).plugins["slow-init"].initialized is True


def test_an_editable_tree_older_than_recorded_is_never_forced(
    env: Env, notices: list[Notice]
) -> None:
    env.editable["fabricgym"] = True
    setup_home(env)
    ws = (env.tmp / "ws").resolve()
    write(env.src / "fabric/profiles/a.yaml", "name: from the older branch\n")
    env.versions["fabricgym"] = "0.15.0"
    warning = (
        "WARNING: this is fabricgym 0.15.0 but the installation was set up by 0.16.0; "
        "behavior that looks wrong may come from that"
    )

    installation.setup(bootstrap_dir=env.home_bootstrap)
    installation.refresh(installation.open(refresh=False))

    assert (ws / "fabric/profiles/a.yaml").read_text() == "name: a\n"
    assert read_record(env.home_bootstrap).fabricgym.version == "0.16.0"
    notices.clear()
    installation.open()
    assert [n.message for n in notices if n.kind == "version-warning"] == [warning]


def test_keep_concurrent_initialize_keeps_what_another_process_recorded() -> None:
    def record(**plugins: PluginRecord) -> InstallRecord:
        return InstallRecord(workspace=".", fabricgym=CoreRecord(version="0.16.0"), plugins=plugins)

    base = record(
        a=PluginRecord(version="1"), b=PluginRecord(version="1"), c=PluginRecord(version="1")
    )
    on_disk = record(
        a=PluginRecord(version="1", initialized=True),
        b=PluginRecord(version="1", note="unsupported platform"),
        c=PluginRecord(version="1", pending=True, note="install failed"),
    )
    new = record(
        a=PluginRecord(version="2"), b=PluginRecord(version="2"), c=PluginRecord(version="2")
    )

    merged = reconcile.keep_concurrent_initialize(new, on_disk, base)

    assert merged.plugins["a"] == PluginRecord(version="2", initialized=True)
    assert merged.plugins["b"] == PluginRecord(version="2", note="unsupported platform")
    assert merged.plugins["c"] == PluginRecord(version="2")
    stale = record(b=PluginRecord(version="1", note="unsupported platform"))
    new_b = record(b=PluginRecord(version="2"))
    assert reconcile.keep_concurrent_initialize(new_b, stale, stale).plugins["b"].note is None


def test_malformed_local_settings_fail_setup_before_writing(env: Env) -> None:
    write(env.tmp / "ws/config/fabricgym.local.yaml", "hosts: [unclosed\n")
    with pytest.raises(installation.InstallationError, match="fabricgym.local.yaml"):
        setup_home(env)
    assert not env.home_bootstrap.exists()
    assert not (env.tmp / "ws/results").exists()


def test_setup_reports_the_labs_file_move(env: Env) -> None:
    ws = (env.tmp / "ws").resolve()
    old = write(ws / "fabric/fabric.local.yaml", "lab_dirs: []\n")
    expected = (old, ws / "config/labs.yaml")

    dry = setup_home(env, dry_run=True)
    assert dry.labs_move == expected
    assert old.is_file()

    real = setup_home(env)
    assert real.labs_move == expected
    assert (ws / "config/labs.yaml").read_text() == "lab_dirs: []\n"
    assert setup_home(env).labs_move is None


def test_setup_report_mappings_are_read_only(env: Env) -> None:
    report = setup_home(env)
    with pytest.raises(TypeError):
        report.declined["x"] = "y"  # type: ignore[index]
    with pytest.raises(TypeError):
        report.settings_changed["x"] = ("a", "b")  # type: ignore[index]


def test_check_gets_its_own_component_files(env: Env) -> None:
    recipe = write(env.tmp / "plugin-src/recipe.yaml", "steps: []\n")
    seen: list[list[str]] = []

    def check(ctx: SetupContext) -> list[str]:
        seen.append(sorted(ctx.files))
        return []

    env.plugins.append(
        SetupComponent(
            name="demo-plugin",
            shipped=lambda: {"fabric/recipes/demo.yaml": recipe},
            check=check,
        )
    )
    env.versions["demo-plugin"] = "1.0.0"
    setup_home(env)

    installation.verify(installation.open())

    assert seen == [["fabric/recipes/demo.yaml"]]


def test_old_state_files_are_no_installation_and_setup_adopts_them(env: Env) -> None:
    state = env.home_bootstrap
    write(state / "web-state.json", "{}\n")
    write(state / "logs/web.log", "old\n")
    before = sorted(p.relative_to(state) for p in state.rglob("*"))

    with pytest.raises(installation.NoInstallationError):
        installation.open()
    assert sorted(p.relative_to(state) for p in state.rglob("*")) == before

    report = installation.setup(workspace=env.tmp / "ws")

    assert report.bootstrap_dir == state
    assert state not in report.created
    assert (state / "web-state.json").read_text() == "{}\n"
    assert (state / "logs/web.log").read_text() == "old\n"
    assert installation.open().rule == "home"


def test_setup_makes_the_results_dirs_in_the_answered_root(env: Env) -> None:
    elsewhere = env.tmp / "data" / "fg"
    planned = setup_home(env, answers={"results.base_dir": str(elsewhere)}, dry_run=True)
    assert elsewhere / "runs" in planned.created
    assert not elsewhere.exists()

    report = setup_home(env, answers={"results.base_dir": str(elsewhere)})
    for sub in ("runs", "reports", "experiments"):
        assert (elsewhere / sub).is_dir()
        assert elsewhere / sub in report.created
    assert not (env.tmp / "ws" / "results").exists()


def test_setup_ignores_the_results_root_variable(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Setup records the installation, not a session: the env var does not move its dirs."""
    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(env.tmp / "session"))
    setup_home(env)
    assert (env.tmp / "ws" / "results" / "runs").is_dir()
    assert not (env.tmp / "session").exists()


def test_the_api_bootstrap_dir_follows_the_value_rule(env):
    report = installation.setup(workspace=env.tmp / "ws", bootstrap_dir=env.tmp / "lab")
    assert report.bootstrap_dir == env.tmp / "lab" / ".fabricgym"
    assert installation.open(bootstrap_dir=env.tmp / "lab").bootstrap_dir == report.bootstrap_dir
