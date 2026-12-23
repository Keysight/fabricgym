"""The installation identity: what FabricGym stamps on the resources it creates."""

import hashlib
import os
from pathlib import Path

import pytest

from fabricgym._config.installation.api import current
from fabricgym._config.installation.identity import (
    BOOTSTRAP_LABEL,
    COMPONENT_LABEL,
    INSTALLATION_LABEL,
    RUN_LABEL,
    USER_LABEL,
    LabelOwner,
    current_identity,
    identity_of,
    installation_id,
)


def test_installation_id_is_first_8_hex_of_the_resolved_bootstrap_sha256(tmp_path: Path) -> None:
    bootstrap = tmp_path / ".fabricgym"
    bootstrap.mkdir()
    expected = hashlib.sha256(str(bootstrap.resolve()).encode()).hexdigest()[:8]
    assert installation_id(bootstrap) == expected


def test_installation_id_resolves_symlinks(tmp_path: Path) -> None:
    real = tmp_path / "real" / ".fabricgym"
    real.mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "real")
    assert installation_id(link / ".fabricgym") == installation_id(real)


def test_two_bootstrap_dirs_have_different_ids(tmp_path: Path) -> None:
    assert installation_id(tmp_path / "a" / ".fabricgym") != installation_id(
        tmp_path / "b" / ".fabricgym"
    )


def test_labels_name_the_resolved_bootstrap_user_and_id(tmp_path: Path) -> None:
    ident = identity_of(tmp_path / ".fabricgym", user="alice")
    assert ident.labels() == {
        BOOTSTRAP_LABEL: str((tmp_path / ".fabricgym").resolve()),
        USER_LABEL: "alice",
        INSTALLATION_LABEL: installation_id(tmp_path / ".fabricgym"),
    }


def test_labels_add_component_and_run_only_when_given(tmp_path: Path) -> None:
    ident = identity_of(tmp_path / ".fabricgym", user="alice")
    labels = ident.labels(component="gnmi-collector", run="/r/marker")
    assert labels[COMPONENT_LABEL] == "gnmi-collector"
    assert labels[RUN_LABEL] == "/r/marker"
    assert COMPONENT_LABEL not in ident.labels()
    assert RUN_LABEL not in ident.labels()


def test_docker_label_args_spell_each_label_as_a_flag(tmp_path: Path) -> None:
    ident = identity_of(tmp_path / ".fabricgym", user="alice")
    args = ident.docker_label_args(component="c")
    pairs = [args[i + 1] for i in range(0, len(args), 2) if args[i] == "--label"]
    assert len(pairs) * 2 == len(args)
    assert f"{USER_LABEL}=alice" in pairs
    assert f"{COMPONENT_LABEL}=c" in pairs


def test_label_owner_is_mine_for_my_bootstrap_label(tmp_path: Path) -> None:
    ident = identity_of(tmp_path / ".fabricgym", user="alice")
    assert ident.label_owner(ident.labels()) is LabelOwner.MINE


def test_label_owner_is_other_for_another_bootstrap_label(tmp_path: Path) -> None:
    mine = identity_of(tmp_path / "a" / ".fabricgym", user="alice")
    theirs = identity_of(tmp_path / "b" / ".fabricgym", user="alice")
    assert mine.label_owner(theirs.labels()) is LabelOwner.OTHER


def test_label_owner_is_unlabelled_without_a_bootstrap_label(tmp_path: Path) -> None:
    ident = identity_of(tmp_path / ".fabricgym", user="alice")
    assert ident.label_owner({"containerlab": "x", USER_LABEL: "alice"}) is LabelOwner.UNLABELLED


def test_is_under_accepts_paths_inside_the_bootstrap_subdir(tmp_path: Path) -> None:
    ident = identity_of(tmp_path / ".fabricgym", user="alice")
    assert ident.is_under(tmp_path / ".fabricgym" / "tmp" / "x.clab.yaml", "tmp")
    assert not ident.is_under(tmp_path / ".fabricgym" / "other" / "x.clab.yaml", "tmp")
    assert not ident.is_under(tmp_path / "elsewhere" / ".fabricgym" / "tmp" / "x", "tmp")
    # A sibling whose name merely starts with the same characters is not inside.
    assert not ident.is_under(str(tmp_path / ".fabricgym") + "-x/tmp/f", "")


def test_is_under_matches_both_the_spelled_and_resolved_bootstrap(tmp_path: Path) -> None:
    (tmp_path / "real" / ".fabricgym" / "tmp").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "real")
    ident = identity_of(tmp_path / "link" / ".fabricgym", user="alice")
    assert ident.is_under(tmp_path / "link" / ".fabricgym" / "tmp" / "f", "tmp")
    assert ident.is_under(tmp_path / "real" / ".fabricgym" / "tmp" / "f", "tmp")


def test_current_identity_is_the_current_installation() -> None:
    ident = current_identity()
    assert ident.bootstrap_dir == current().bootstrap_dir.resolve()
    assert ident.user


def test_user_falls_back_when_the_login_name_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import getpass

    def boom() -> str:
        raise OSError("no login name")

    monkeypatch.setattr(getpass, "getuser", boom)
    ident = identity_of(tmp_path / ".fabricgym")
    assert ident.user == (str(os.getuid()) if hasattr(os, "getuid") else "unknown")
