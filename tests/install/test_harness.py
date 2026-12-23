"""The container matches the environment the test tier names (docs/site/contributing/testing.md#install)."""

from __future__ import annotations

from ._checks import shipped_manifest
from ._container import Container


def test_the_user_is_not_root_and_home_is_empty(container: Container) -> None:
    assert container.ok("id -u").out.strip() != "0"
    assert container.ok("ls -A ~").out == ""


def test_shell_is_set(container: Container) -> None:
    assert container.ok("echo $SHELL").out.strip() == "/bin/bash"


def test_the_tools_the_spec_names_are_present(container: Container) -> None:
    for tool in ("bash", "zsh", "git", "uv", "just", "python3"):
        container.ok(f"command -v {tool}")
    container.ok("test -f /usr/share/bash-completion/bash_completion")


def test_fabricgym_is_installed_only_from_the_wheel(installed: Container) -> None:
    loc = installed.ok("python3 -c 'import fabricgym; print(fabricgym.__file__)'").out
    assert loc.startswith("/usr/local/lib/python3.13/site-packages/")


def test_the_shipped_manifest_is_the_wheels_payload_with_its_hashes(installed: Container) -> None:
    manifest = shipped_manifest(installed)
    package = installed.ok(
        "python3 -c 'import fabricgym, os; print(os.path.dirname(fabricgym.__file__))'"
    )
    installed_file = f"{package.out.strip()}/_payload/config/fabricgym.yaml"
    digest = installed.ok(f"sha256sum {installed_file}").out.split()[0]
    assert manifest["config/fabricgym.yaml"] == digest
    assert not [path for path in manifest if "__pycache__" in path]


def test_paths_with_a_tilde_and_awkward_characters_round_trip(container: Container) -> None:
    path = "~/a b/c'd.txt"
    container.ok("mkdir -p ~/'a b'")
    assert not container.exists(path)
    container.write(path, "text\n")
    assert container.exists(path)
    assert container.read(path) == "text\n"
    assert container.ok('cat "/home/tester/a b/c\'d.txt"').out == "text\n"
