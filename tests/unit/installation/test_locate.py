"""Bootstrap directory discovery (docs/site/contributing/design/installation.md#discovery)."""

from pathlib import Path
from typing import Literal

import pytest

from fabricgym._config.installation.errors import InstallationError, NoInstallationError
from fabricgym._config.installation.locate import (
    BOOTSTRAP_ENV,
    Located,
    bootstrap_dir_from,
    is_installation,
    locate,
)

pytestmark = pytest.mark.unit


def make_installation(parent: Path) -> Path:
    bootstrap = parent / ".fabricgym"
    bootstrap.mkdir(parents=True)
    (bootstrap / "fabricgym.yaml").write_text("workspace: /some/workspace\n")
    return bootstrap


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    cwd = tmp_path / "cwd"
    home = tmp_path / "home"
    cwd.mkdir()
    home.mkdir()
    return cwd, home


def test_flag_beats_env(tmp_path: Path, dirs: tuple[Path, Path]) -> None:
    cwd, home = dirs
    flag = make_installation(tmp_path / "flag")
    env = make_installation(tmp_path / "env")
    found = locate(flag=flag, cwd=cwd, home=home, environ={BOOTSTRAP_ENV: str(env)})
    assert found == Located(flag, "flag")


def test_env_beats_cwd(tmp_path: Path, dirs: tuple[Path, Path]) -> None:
    cwd, home = dirs
    make_installation(cwd)
    env = make_installation(tmp_path / "env")
    found = locate(cwd=cwd, home=home, environ={BOOTSTRAP_ENV: str(env)})
    assert found == Located(env, "env")


def test_cwd_beats_home(dirs: tuple[Path, Path]) -> None:
    cwd, home = dirs
    here = make_installation(cwd)
    make_installation(home)
    assert locate(cwd=cwd, home=home, environ={}) == Located(here, "cwd")


def test_run_from_home_the_home_installation_is_found_by_home(dirs: tuple[Path, Path]) -> None:
    _, home = dirs
    there = make_installation(home)
    assert locate(cwd=home, home=home, environ={}) == Located(there, "home")
    # The same directory spelled differently is still the home installation.
    (home / "sub").mkdir()
    assert locate(cwd=home / "sub" / "..", home=home, environ={}) == Located(there, "home")


def test_home_is_the_last_resort(dirs: tuple[Path, Path]) -> None:
    cwd, home = dirs
    there = make_installation(home)
    assert locate(cwd=cwd, home=home, environ={}) == Located(there, "home")


def test_ancestors_are_not_searched(tmp_path: Path, dirs: tuple[Path, Path]) -> None:
    _, home = dirs
    make_installation(tmp_path / "top")
    deep = tmp_path / "top" / "a" / "b"
    deep.mkdir(parents=True)
    with pytest.raises(NoInstallationError):
        locate(cwd=deep, home=home, environ={})


def test_state_only_dir_is_not_an_installation(dirs: tuple[Path, Path]) -> None:
    cwd, home = dirs
    state = home / ".fabricgym"
    state.mkdir()
    (state / "web-state.json").write_text("{}")
    assert not is_installation(state)
    with pytest.raises(NoInstallationError):
        locate(cwd=cwd, home=home, environ={})


def test_yaml_without_workspace_key_is_not_an_installation(
    dirs: tuple[Path, Path],
) -> None:
    cwd, home = dirs
    bootstrap = home / ".fabricgym"
    bootstrap.mkdir()
    (bootstrap / "fabricgym.yaml").write_text("other: 1\n")
    assert not is_installation(bootstrap)
    with pytest.raises(NoInstallationError):
        locate(cwd=cwd, home=home, environ={})


@pytest.mark.parametrize("content", ["", "- a\n- b\n", "workspace: [unclosed\n"])
def test_unusable_yaml_is_not_an_installation(tmp_path: Path, content: str) -> None:
    bootstrap = tmp_path / ".fabricgym"
    bootstrap.mkdir()
    (bootstrap / "fabricgym.yaml").write_text(content)
    assert not is_installation(bootstrap)


def test_missing_directory_is_not_an_installation(tmp_path: Path) -> None:
    assert not is_installation(tmp_path / "nope")


def test_no_installation_message_is_exact(dirs: tuple[Path, Path]) -> None:
    cwd, home = dirs
    with pytest.raises(NoInstallationError) as info:
        locate(cwd=cwd, home=home, environ={})
    assert str(info.value) == (
        "No FabricGym installation found (looked for ./.fabricgym and ~/.fabricgym).\n"
        "Run: fabricgym setup"
    )
    assert isinstance(info.value, InstallationError)
    assert isinstance(info.value, RuntimeError)


def test_env_pointing_at_nothing_names_the_path(tmp_path: Path, dirs: tuple[Path, Path]) -> None:
    cwd, home = dirs
    make_installation(cwd)
    missing = tmp_path / "missing" / ".fabricgym"
    with pytest.raises(NoInstallationError) as info:
        locate(cwd=cwd, home=home, environ={BOOTSTRAP_ENV: str(missing)})
    assert str(missing) in str(info.value)
    assert BOOTSTRAP_ENV in str(info.value)


def test_flag_pointing_at_nothing_names_the_path(tmp_path: Path, dirs: tuple[Path, Path]) -> None:
    cwd, home = dirs
    missing = tmp_path / "missing" / ".fabricgym"
    with pytest.raises(NoInstallationError) as info:
        locate(flag=missing, cwd=cwd, home=home, environ={})
    assert str(missing) in str(info.value)
    assert "--bootstrap-dir" in str(info.value)


def test_empty_env_value_is_ignored(dirs: tuple[Path, Path]) -> None:
    cwd, home = dirs
    here = make_installation(cwd)
    assert locate(cwd=cwd, home=home, environ={BOOTSTRAP_ENV: ""}) == Located(here, "cwd")


def test_defaults_come_from_the_process(
    monkeypatch: pytest.MonkeyPatch, dirs: tuple[Path, Path]
) -> None:
    cwd, home = dirs
    there = make_installation(home)
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv(BOOTSTRAP_ENV, raising=False)
    assert locate() == Located(there, "home")


@pytest.mark.parametrize("source", ["flag", "env"])
def test_a_tilde_in_the_flag_or_env_is_expanded(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, source: Literal["flag", "env"]
) -> None:
    cwd, home = dirs
    monkeypatch.setenv("HOME", str(home))
    bootstrap = make_installation(home / "x")
    given = "~/x/.fabricgym"

    if source == "flag":
        found = locate(flag=Path(given), cwd=cwd, home=home, environ={})
    else:
        found = locate(cwd=cwd, home=home, environ={BOOTSTRAP_ENV: given})

    assert found == Located(bootstrap, source)


@pytest.mark.parametrize(
    "given, expected",
    [
        ("~/.fabricgym", "home/.fabricgym"),
        (".", "cwd/.fabricgym"),
        ("./", "cwd/.fabricgym"),
        ("~/lab", "home/lab/.fabricgym"),
        ("~/lab/", "home/lab/.fabricgym"),
        ("~/lab/.fabricgym", "home/lab/.fabricgym"),
        ("~/lab/.fabricgym/", "home/lab/.fabricgym"),
        ("lab", "cwd/lab/.fabricgym"),
    ],
)
def test_a_bootstrap_value_names_dot_fabricgym_or_the_directory_to_create_it_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, given: str, expected: str
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert bootstrap_dir_from(given, cwd=tmp_path / "cwd") == tmp_path / expected


@pytest.mark.parametrize("source", ["flag", "env"])
def test_the_flag_and_the_env_follow_the_value_rule(
    tmp_path: Path, dirs: tuple[Path, Path], source: str
) -> None:
    cwd, home = dirs
    bootstrap = make_installation(tmp_path / "lab")
    if source == "flag":
        found = locate(flag=tmp_path / "lab", cwd=cwd, home=home, environ={})
    else:
        found = locate(cwd=cwd, home=home, environ={BOOTSTRAP_ENV: str(tmp_path / "lab")})
    assert found == Located(bootstrap, "flag" if source == "flag" else "env")


def test_a_value_naming_no_installation_reports_the_dot_fabricgym_path(
    tmp_path: Path, dirs: tuple[Path, Path]
) -> None:
    with pytest.raises(NoInstallationError) as info:
        locate(flag=tmp_path / "missing", cwd=dirs[0], home=dirs[1], environ={})
    assert str(info.value) == (
        f"No FabricGym installation at {tmp_path / 'missing' / '.fabricgym'} "
        "(from --bootstrap-dir).\nRun: fabricgym setup"
    )
