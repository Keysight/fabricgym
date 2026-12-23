"""The shell profile block (docs/site/contributing/design/installation.md#d16)."""

import os
import stat
from pathlib import Path

import pytest

from fabricgym._config.installation.locate import BOOTSTRAP_ENV
from fabricgym._config.installation.profile import (
    ProfileEdit,
    apply_profile_edit,
    plan_profile_edit,
    profile_file,
)

pytestmark = pytest.mark.unit

BEGIN = "# >>> fabricgym bootstrap directory >>>"
END = "# <<< fabricgym bootstrap directory <<<"


def _block(path: str) -> str:
    return f'{BEGIN}\nexport {BOOTSTRAP_ENV}="{path}"\n{END}\n'


def _plan_apply(profile: Path, bootstrap: str) -> ProfileEdit:
    edit = plan_profile_edit(profile, Path(bootstrap))
    apply_profile_edit(edit)
    return edit


def test_zsh_uses_zshenv(tmp_path: Path) -> None:
    assert profile_file("/bin/zsh", tmp_path) == tmp_path / ".zshenv"
    assert profile_file("/opt/homebrew/bin/zsh", tmp_path) == tmp_path / ".zshenv"


def test_bash_picks_first_existing_of_three(tmp_path: Path) -> None:
    (tmp_path / ".profile").write_text("")
    assert profile_file("/bin/bash", tmp_path) == tmp_path / ".profile"
    (tmp_path / ".bash_login").write_text("")
    assert profile_file("/bin/bash", tmp_path) == tmp_path / ".bash_login"
    (tmp_path / ".bash_profile").write_text("")
    assert profile_file("/bin/bash", tmp_path) == tmp_path / ".bash_profile"


def test_bash_with_none_creates_profile(tmp_path: Path) -> None:
    path = profile_file("/bin/bash", tmp_path)
    assert path == tmp_path / ".profile"
    assert not path.exists()
    _plan_apply(path, "/x/.fabricgym")
    assert path.read_text() == _block("/x/.fabricgym")
    assert stat.S_IMODE(path.stat().st_mode) == 0o644


def test_other_shell_is_print_only(tmp_path: Path) -> None:
    assert profile_file("/usr/bin/fish", tmp_path) is None
    edit = plan_profile_edit(None, Path("/x/.fabricgym"))
    assert edit.action == "print-only"
    assert edit.path is None
    assert edit.lines == _block("/x/.fabricgym")
    apply_profile_edit(edit)


def test_append_keeps_existing_content_and_adds_newline(tmp_path: Path) -> None:
    profile = tmp_path / ".zshenv"
    profile.write_text("alias a=b")
    edit = _plan_apply(profile, "/x/.fabricgym")
    assert edit.action == "append"
    assert profile.read_text() == "alias a=b\n" + _block("/x/.fabricgym")


def test_second_run_same_path_is_noop(tmp_path: Path) -> None:
    profile = tmp_path / ".zshenv"
    _plan_apply(profile, "/x/.fabricgym")
    before = profile.read_text()
    edit = _plan_apply(profile, "/x/.fabricgym")
    assert edit.action == "noop"
    assert profile.read_text() == before
    assert before.count(f"{BOOTSTRAP_ENV}=") == 1


def test_block_with_other_path_is_replaced_in_place(tmp_path: Path) -> None:
    profile = tmp_path / ".zshenv"
    profile.write_text(f"before\n{_block('/old/.fabricgym')}after\n")
    edit = plan_profile_edit(profile, Path("/new/.fabricgym"))
    assert edit.action == "replace"
    assert edit.existing == (f'export {BOOTSTRAP_ENV}="/old/.fabricgym"',)
    apply_profile_edit(edit)
    text = profile.read_text()
    assert text == f"before\n{_block('/new/.fabricgym')}after\n"
    assert text.count(f"{BOOTSTRAP_ENV}=") == 1
    assert text.count(BEGIN) == 1


def test_replace_without_trailing_newline_keeps_bytes(tmp_path: Path) -> None:
    profile = tmp_path / ".zshenv"
    profile.write_text(_block("/old").rstrip("\n"))
    _plan_apply(profile, "/new")
    assert profile.read_text() == _block("/new").rstrip("\n")


@pytest.mark.parametrize(
    "line",
    [
        f"export {BOOTSTRAP_ENV}=/mine",
        f'  export {BOOTSTRAP_ENV}="/mine"',
        f"{BOOTSTRAP_ENV}=/mine",
        f"typeset -x {BOOTSTRAP_ENV}=/mine",
        f"declare -x {BOOTSTRAP_ENV}=/mine",
    ],
)
def test_user_assignment_outside_block_is_never_appended_to(tmp_path: Path, line: str) -> None:
    profile = tmp_path / ".zshenv"
    content = f"a=1\n{line}\n"
    profile.write_text(content)
    edit = _plan_apply(profile, "/x/.fabricgym")
    assert edit.action == "foreign"
    assert edit.existing == (line,)
    assert edit.lines == _block("/x/.fabricgym")
    assert profile.read_text() == content
    assert profile.read_text().count(f"{BOOTSTRAP_ENV}=") == 1


def test_commented_assignment_is_not_an_assignment(tmp_path: Path) -> None:
    profile = tmp_path / ".zshenv"
    profile.write_text(f"# export {BOOTSTRAP_ENV}=/old\n")
    edit = plan_profile_edit(profile, Path("/x"))
    assert edit.action == "append"


def test_assignment_outside_block_beside_block_is_foreign(tmp_path: Path) -> None:
    profile = tmp_path / ".zshenv"
    content = f"export {BOOTSTRAP_ENV}=/mine\n{_block('/old')}"
    profile.write_text(content)
    edit = _plan_apply(profile, "/new")
    assert edit.action == "foreign"
    assert profile.read_text() == content


def test_two_blocks_is_foreign(tmp_path: Path) -> None:
    profile = tmp_path / ".zshenv"
    content = _block("/a") + _block("/b")
    profile.write_text(content)
    edit = _plan_apply(profile, "/new")
    assert edit.action == "foreign"
    assert profile.read_text() == content


def test_symlinked_profile_edits_the_target(tmp_path: Path) -> None:
    real = tmp_path / "dotfiles" / "zshenv"
    real.parent.mkdir()
    real.write_text(_block("/old"))
    link = tmp_path / ".zshenv"
    link.symlink_to(real)
    _plan_apply(link, "/new")
    assert link.is_symlink()
    assert real.read_text() == _block("/new")
    assert real.read_text().count(f"{BOOTSTRAP_ENV}=") == 1


def test_symlinked_profile_with_assignment_is_foreign(tmp_path: Path) -> None:
    real = tmp_path / "zshenv"
    real.write_text(f"export {BOOTSTRAP_ENV}=/mine\n")
    link = tmp_path / ".zshenv"
    link.symlink_to(real)
    edit = _plan_apply(link, "/new")
    assert edit.action == "foreign"
    assert real.read_text() == f"export {BOOTSTRAP_ENV}=/mine\n"


def test_mode_is_kept(tmp_path: Path) -> None:
    profile = tmp_path / ".zshenv"
    profile.write_text("x=1\n")
    os.chmod(profile, 0o600)
    _plan_apply(profile, "/new")
    assert stat.S_IMODE(profile.stat().st_mode) == 0o600
    assert not [p for p in tmp_path.iterdir() if p != profile]


@pytest.mark.parametrize(
    "line",
    [
        f"[ -d ~/x ] && export {BOOTSTRAP_ENV}=/mine",
        f"foo; export {BOOTSTRAP_ENV}=/mine",
        f"export PATH=/bin {BOOTSTRAP_ENV}=/mine",
        f"readonly {BOOTSTRAP_ENV}=/mine",
        f"typeset -gx {BOOTSTRAP_ENV}=/mine",
        f"declare -gx {BOOTSTRAP_ENV}=/mine",
        f"export -- {BOOTSTRAP_ENV}=/mine",
        f"(export {BOOTSTRAP_ENV}=/mine)",
        f'export "{BOOTSTRAP_ENV}=/mine"',
        f"export '{BOOTSTRAP_ENV}=/mine'",
        f"{BOOTSTRAP_ENV}+=/mine",
        f"export {BOOTSTRAP_ENV}+=/mine",
    ],
)
def test_hand_written_assignment_forms_are_foreign(tmp_path: Path, line: str) -> None:
    profile = tmp_path / ".zshenv"
    content = f"{line}\n"
    profile.write_text(content)
    edit = _plan_apply(profile, "/x")
    assert edit.action == "foreign"
    assert profile.read_text() == content


@pytest.mark.parametrize("line", [f"  # export {BOOTSTRAP_ENV}=/old", f"X_{BOOTSTRAP_ENV}=1"])
def test_comment_and_lookalike_are_not_assignments(tmp_path: Path, line: str) -> None:
    profile = tmp_path / ".zshenv"
    profile.write_text(line + "\n")
    assert plan_profile_edit(profile, Path("/x")).action == "append"


def test_non_utf8_profile_round_trips(tmp_path: Path) -> None:
    profile = tmp_path / ".zshenv"
    profile.write_bytes(b"# caf\xe9\n")
    _plan_apply(profile, "/x")
    assert profile.read_bytes() == b"# caf\xe9\n" + _block("/x").encode()


def test_replace_in_crlf_file_uses_crlf(tmp_path: Path) -> None:
    profile = tmp_path / ".zshenv"
    profile.write_bytes(_block("/old").replace("\n", "\r\n").encode())
    _plan_apply(profile, "/new")
    assert profile.read_bytes() == _block("/new").replace("\n", "\r\n").encode()


def test_stale_plan_raises_and_writes_nothing(tmp_path: Path) -> None:
    profile = tmp_path / ".zshenv"
    profile.write_text(_block("/old"))
    edit = plan_profile_edit(profile, Path("/new"))
    changed = f"export {BOOTSTRAP_ENV}=/mine\n{_block('/old')}"
    profile.write_text(changed)
    with pytest.raises(ValueError, match="changed since"):
        apply_profile_edit(edit)
    assert profile.read_text() == changed


@pytest.mark.parametrize("text", [f"{BEGIN}\nx=1\n", f"x=1\n{END}\n"])
def test_unterminated_or_stray_marker_is_foreign(tmp_path: Path, text: str) -> None:
    profile = tmp_path / ".zshenv"
    profile.write_text(text)
    edit = _plan_apply(profile, "/x")
    assert edit.action == "foreign"
    assert profile.read_text() == text


def test_mode_is_kept_on_replace(tmp_path: Path) -> None:
    profile = tmp_path / ".zshenv"
    profile.write_text(_block("/old"))
    os.chmod(profile, 0o600)
    _plan_apply(profile, "/new")
    assert stat.S_IMODE(profile.stat().st_mode) == 0o600
