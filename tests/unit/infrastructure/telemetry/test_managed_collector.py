"""The managed gNMI collector takes the host's one collector slot only from itself.

Port 9116 is one per host, so before starting, the collector looks at every
container that could hold the slot: anything labelled as a FabricGym gNMI
collector, and the pre-label name ``fabricgym-gnmic``. It removes its own, and
another installation's whose run has ended, and refuses anything else by name
(docs/site/contributing/design/installation.md#telemetry-ownership). The host is a fake Docker
(tests/unit/fake_docker.py): removing a container the test did not allow
fails the test.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from fabricgym._application.exceptions import TelemetryError
from fabricgym._config.installation.identity import (
    InstallationIdentity,
    current_identity,
    identity_of,
)
from fabricgym._infrastructure.telemetry.managed_collector import (
    COMPONENT,
    LEGACY_NAME,
    ManagedCollector,
)
from tests.unit.fake_docker import FakeContainer, FakeDocker


@pytest.fixture
def me() -> InstallationIdentity:
    return current_identity()


@pytest.fixture
def other(tmp_path: Path) -> InstallationIdentity:
    return identity_of(tmp_path / "home" / "bob" / ".fabricgym", user="bob")


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    path = tmp_path / "workspace" / "telemetry"
    path.mkdir(parents=True)
    return path


def _collector(project_dir: Path, me: InstallationIdentity, **kw) -> ManagedCollector:
    return ManagedCollector(project_dir, identity=me, **kw)


def _live_marker(tmp_path: Path) -> Path:
    marker = tmp_path / "results" / ".in_progress.live"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(f"{os.getpid()}\n")
    return marker


def _labelled(ident: InstallationIdentity, name: str, run: Path | None = None) -> FakeContainer:
    return FakeContainer(
        name=name,
        labels=ident.labels(component=COMPONENT, run=None if run is None else str(run)),
    )


def test_name_is_per_installation(project_dir, me):
    assert _collector(project_dir, me).name == f"fabricgym-gnmic-{me.id8}"


def test_labels_name_the_installation_component_and_run(project_dir, me, tmp_path):
    marker = tmp_path / "results" / ".in_progress.r1"
    args = _collector(project_dir, me, run_marker=marker).label_args()
    assert args == me.docker_label_args(component="gnmi-collector", run=str(marker))


def test_labels_omit_the_run_when_no_run_started_it(project_dir, me):
    args = _collector(project_dir, me).label_args()
    assert "fabricgym.run" not in " ".join(args)


def test_empty_host_claims_without_removing(monkeypatch, project_dir, me):
    docker = FakeDocker.of([]).install(monkeypatch)
    _collector(project_dir, me).claim_slot()
    assert docker.removal_calls == []


def test_my_labelled_collector_is_removed(monkeypatch, project_dir, me):
    mine = _labelled(me, f"fabricgym-gnmic-{me.id8}")
    docker = FakeDocker.of([mine], removable={mine.name}).install(monkeypatch)
    _collector(project_dir, me).claim_slot()
    assert docker.removed == [mine.name]


def test_my_legacy_collector_is_adopted_by_its_mount(monkeypatch, project_dir, me):
    legacy = FakeContainer(
        name=LEGACY_NAME,
        labels={},
        mounts={str((project_dir / "gnmic.yaml").resolve()): "/app/gnmic.yaml"},
    )
    docker = FakeDocker.of([legacy], removable={LEGACY_NAME}).install(monkeypatch)
    _collector(project_dir, me).claim_slot()
    assert docker.removed == [LEGACY_NAME]


def test_my_legacy_polling_collector_is_adopted_by_its_mount(monkeypatch, project_dir, me):
    legacy = FakeContainer(
        name=LEGACY_NAME,
        labels={},
        mounts={str(project_dir / "gnmic.yaml"): "/app/gnmi_exporter.yaml"},
    )
    docker = FakeDocker.of([legacy], removable={LEGACY_NAME}).install(monkeypatch)
    _collector(project_dir, me).claim_slot()
    assert docker.removed == [LEGACY_NAME]


def test_another_installations_live_collector_is_refused_by_user(
    monkeypatch, project_dir, me, other, tmp_path
):
    theirs = _labelled(other, f"fabricgym-gnmic-{other.id8}", run=_live_marker(tmp_path))
    docker = FakeDocker.of([theirs]).install(monkeypatch)
    with pytest.raises(TelemetryError) as err:
        _collector(project_dir, me).claim_slot()
    message = str(err.value)
    assert theirs.name in message
    assert "user bob" in message
    assert str(other.bootstrap_dir) not in message
    assert "9116" in message
    assert docker.removal_calls == []


def test_another_installations_collector_without_a_run_is_refused(
    monkeypatch, project_dir, me, other
):
    theirs = _labelled(other, f"fabricgym-gnmic-{other.id8}")
    FakeDocker.of([theirs]).install(monkeypatch)
    with pytest.raises(TelemetryError, match="user bob"):
        _collector(project_dir, me).claim_slot()


def test_another_installations_stale_collector_is_removed(
    monkeypatch, project_dir, me, other, tmp_path
):
    gone = tmp_path / "results" / ".in_progress.ended"
    theirs = _labelled(other, f"fabricgym-gnmic-{other.id8}", run=gone)
    docker = FakeDocker.of([theirs], removable={theirs.name}).install(monkeypatch)
    _collector(project_dir, me).claim_slot()
    assert docker.removed == [theirs.name]


def test_another_installations_dead_pid_marker_is_stale(
    monkeypatch, project_dir, me, other, tmp_path
):
    marker = tmp_path / "results" / ".in_progress.crashed"
    marker.parent.mkdir(parents=True)
    marker.write_text("999999999\n")
    theirs = _labelled(other, f"fabricgym-gnmic-{other.id8}", run=marker)
    docker = FakeDocker.of([theirs], removable={theirs.name}).install(monkeypatch)
    _collector(project_dir, me).claim_slot()
    assert docker.removed == [theirs.name]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads through chmod 000")
def test_an_unreadable_marker_counts_as_alive(monkeypatch, project_dir, me, other, tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    marker = locked / ".in_progress.r"
    marker.write_text(f"{os.getpid()}\n")
    locked.chmod(0)
    try:
        theirs = _labelled(other, f"fabricgym-gnmic-{other.id8}", run=marker)
        docker = FakeDocker.of([theirs]).install(monkeypatch)
        with pytest.raises(TelemetryError, match="user bob"):
            _collector(project_dir, me).claim_slot()
        assert docker.removal_calls == []
    finally:
        locked.chmod(0o700)


def test_an_attached_style_collector_is_refused(monkeypatch, project_dir, me, tmp_path):
    attached = FakeContainer(
        name=LEGACY_NAME,
        labels={"com.docker.compose.project": "attached"},
        mounts={str(tmp_path / "srv" / "attached"): "/etc/fabricgym"},
    )
    docker = FakeDocker.of([attached]).install(monkeypatch)
    with pytest.raises(TelemetryError) as err:
        _collector(project_dir, me).claim_slot()
    assert LEGACY_NAME in str(err.value)
    assert "not started by this installation" in str(err.value)
    assert "9116" in str(err.value)
    assert docker.removal_calls == []


def test_another_workspaces_legacy_collector_is_refused(monkeypatch, project_dir, me, tmp_path):
    elsewhere = tmp_path / "other-workspace" / "telemetry" / "gnmic.yaml"
    legacy = FakeContainer(name=LEGACY_NAME, labels={}, mounts={str(elsewhere): "/app/gnmic.yaml"})
    FakeDocker.of([legacy]).install(monkeypatch)
    with pytest.raises(TelemetryError, match="not started by this installation"):
        _collector(project_dir, me).claim_slot()


def test_an_exited_foreign_collector_does_not_hold_the_slot(monkeypatch, project_dir, me):
    """An exited container binds no port and has another name: nothing to refuse."""
    attached = FakeContainer(name=LEGACY_NAME, labels={}, running=False)
    docker = FakeDocker.of([attached]).install(monkeypatch)
    _collector(project_dir, me).claim_slot()
    assert docker.removal_calls == []


def test_stop_removes_only_mine(monkeypatch, project_dir, me, other, tmp_path):
    mine = _labelled(me, f"fabricgym-gnmic-{me.id8}")
    theirs = _labelled(other, f"fabricgym-gnmic-{other.id8}", run=tmp_path / "gone")
    docker = FakeDocker.of([mine, theirs], removable={mine.name}).install(monkeypatch)
    assert _collector(project_dir, me).stop() == [mine.name]
    assert docker.removed == [mine.name]


def test_stop_removes_my_legacy_collector(monkeypatch, project_dir, me):
    legacy = FakeContainer(
        name=LEGACY_NAME, labels={}, mounts={str(project_dir / "gnmic.yaml"): "/app/gnmic.yaml"}
    )
    docker = FakeDocker.of([legacy], removable={LEGACY_NAME}).install(monkeypatch)
    assert _collector(project_dir, me).stop() == [LEGACY_NAME]
    assert docker.removed == [LEGACY_NAME]


def test_stop_with_nothing_running_is_a_no_op(monkeypatch, project_dir, me):
    docker = FakeDocker.of([]).install(monkeypatch)
    assert _collector(project_dir, me).stop() == []
    assert docker.removal_calls == []


def test_mine_lists_without_removing(monkeypatch, project_dir, me, other):
    mine = _labelled(me, f"fabricgym-gnmic-{me.id8}")
    theirs = _labelled(other, f"fabricgym-gnmic-{other.id8}")
    docker = FakeDocker.of([mine, theirs]).install(monkeypatch)
    assert _collector(project_dir, me).mine() == [mine.name]
    assert docker.removal_calls == []


def test_identity_defaults_to_the_current_installation(project_dir, me):
    assert ManagedCollector(project_dir).name == f"fabricgym-gnmic-{me.id8}"
