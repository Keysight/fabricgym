"""The tracking file (docs/site/contributing/design/installation.md#model, #d6)."""

import os
import shutil
from pathlib import Path

import pytest
import yaml

from fabricgym._config.installation.errors import InstallationError
from fabricgym._config.installation.locate import is_installation
from fabricgym._config.installation.record import (
    HEADER,
    CoreRecord,
    InstallRecord,
    PluginRecord,
    encode_workspace,
    read_record,
    workspace_path,
    write_record,
)

pytestmark = pytest.mark.unit

EXPECTED_HEADER = (
    "# FabricGym installation tracking. This file records where the workspace is\n"
    "# and which versions and files were set up. It is the only configuration in\n"
    "# this directory, and it is for setup and installation tracking only.\n"
    "# Every other setting goes in <workspace>/config/ (see fabricgym.local.yaml\n"
    "# there); `fabricgym setup verify` prints the path. Do not put settings here.\n"
)


def make_record(workspace: str = ".") -> InstallRecord:
    return InstallRecord(
        workspace=workspace,
        fabricgym=CoreRecord(version="0.16.0"),
        plugins={"fabricgym-acme": PluginRecord(version="0.1.0", pending=True, note="x")},
        files={"fabric/profiles/a.yaml": "3f9c"},
    )


def test_header_is_first_and_verbatim(tmp_path: Path) -> None:
    write_record(tmp_path, make_record())
    text = (tmp_path / "fabricgym.yaml").read_text()
    assert HEADER == EXPECTED_HEADER
    assert text.startswith(EXPECTED_HEADER)
    assert is_installation(tmp_path)


def test_round_trip_keeps_files_and_plugins(tmp_path: Path) -> None:
    record = make_record()
    write_record(tmp_path, record)
    assert read_record(tmp_path) == record


def test_workspace_below_parent_is_stored_relative(tmp_path: Path) -> None:
    bootstrap = tmp_path / ".fabricgym"
    assert encode_workspace(bootstrap, tmp_path) == "."
    assert encode_workspace(bootstrap, tmp_path / "ws") == "ws"


def test_workspace_elsewhere_is_absolute(tmp_path: Path) -> None:
    bootstrap = tmp_path / "a" / ".fabricgym"
    other = tmp_path / "b" / "ws"
    assert encode_workspace(bootstrap, other) == str(other.resolve())
    # a sibling of the parent is not "below" it
    assert encode_workspace(bootstrap, tmp_path / "a-other") == str(
        (tmp_path / "a-other").resolve()
    )


def test_copied_portable_install_still_resolves(tmp_path: Path) -> None:
    first = tmp_path / "one"
    (first / ".fabricgym").mkdir(parents=True)
    write_record(first / ".fabricgym", make_record(encode_workspace(first / ".fabricgym", first)))
    copy = tmp_path / "two"
    shutil.copytree(first, copy)
    bootstrap = copy / ".fabricgym"
    assert workspace_path(bootstrap, read_record(bootstrap)) == copy.resolve()


def test_pointer_to_missing_directory_names_the_pointer(tmp_path: Path) -> None:
    write_record(tmp_path, make_record("no/such/dir"))
    with pytest.raises(InstallationError) as exc:
        workspace_path(tmp_path, read_record(tmp_path))
    assert "no/such/dir" in str(exc.value)
    assert str(tmp_path / "fabricgym.yaml") in str(exc.value)


@pytest.mark.parametrize("body", ["workspace:\n", 'workspace: ""\n'])
def test_null_or_empty_pointer_raises(tmp_path: Path, body: str) -> None:
    (tmp_path / "fabricgym.yaml").write_text(body + "fabricgym: {version: 0.16.0}\n")
    with pytest.raises(InstallationError) as exc:
        read_record(tmp_path)
    assert str(tmp_path / "fabricgym.yaml") in str(exc.value)
    assert "workspace" in str(exc.value)


def test_workspace_path_expands_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    (home / "fabricgym").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    bootstrap = tmp_path / "boot"
    bootstrap.mkdir()
    assert workspace_path(bootstrap, make_record("~/fabricgym")) == (home / "fabricgym").resolve()


def test_unreadable_file_raises_installation_error(tmp_path: Path) -> None:
    with pytest.raises(InstallationError):
        read_record(tmp_path)


def test_write_keeps_mode(tmp_path: Path) -> None:
    write_record(tmp_path, make_record())
    path = tmp_path / "fabricgym.yaml"
    path.chmod(0o640)
    write_record(tmp_path, make_record())
    assert path.stat().st_mode & 0o777 == 0o640


def test_write_is_atomic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_record(tmp_path, make_record())
    before = (tmp_path / "fabricgym.yaml").read_text()

    def crash(*_a: object, **_k: object) -> None:
        raise OSError("crash before rename")

    monkeypatch.setattr(os, "replace", crash)
    with pytest.raises(OSError, match="crash"):
        write_record(tmp_path, make_record().model_copy(update={"files": {}}))
    assert (tmp_path / "fabricgym.yaml").read_text() == before
    assert yaml.safe_load(before)["files"] == {"fabric/profiles/a.yaml": "3f9c"}
    assert [p.name for p in tmp_path.iterdir()] == ["fabricgym.yaml"]


def test_system_install_pointer_is_absolute(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / "fabricgym").mkdir(parents=True)
    bootstrap = home / ".fabricgym"
    assert encode_workspace(bootstrap, home / "fabricgym", home=home) == str(
        (home / "fabricgym").resolve()
    )


def test_portable_install_below_home_is_still_relative(tmp_path: Path) -> None:
    home = tmp_path / "home"
    bootstrap = home / "proj" / ".fabricgym"
    assert encode_workspace(bootstrap, home / "proj" / "ws", home=home) == "ws"


def test_unknown_user_pointer_raises_installation_error(tmp_path: Path) -> None:
    with pytest.raises(InstallationError) as exc:
        workspace_path(tmp_path, make_record("~no-such-user-zz9/x"))
    assert "~no-such-user-zz9/x" in str(exc.value)
    assert str(tmp_path / "fabricgym.yaml") in str(exc.value)
