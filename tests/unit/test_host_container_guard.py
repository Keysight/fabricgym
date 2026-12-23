"""The unit suite refuses to create or change containers on the host.

Each ``subprocess`` call passes ``executable=`` pointing at ``true``, so even
a broken guard runs nothing but ``true``. The ``os`` entry points are called
with ``true`` as the program and the guarded command as its arguments.
"""

import os
import shutil
import subprocess

import pytest

TRUE = shutil.which("true")
assert TRUE is not None

CLAB = "ghcr.io/srl-labs/clab:0.60.0"


@pytest.fixture
def refused(_no_real_container_changes: list[str]):
    """The guard's refusals in this test, cleared before its teardown check."""
    yield _no_real_container_changes
    _no_real_container_changes.clear()


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["docker", "run", "--rm", "alpine", "true"], id="docker-run"),
        pytest.param(["docker", "create", "alpine"], id="docker-create"),
        pytest.param(["docker", "start", "c"], id="docker-start"),
        pytest.param(["docker", "restart", "c"], id="docker-restart"),
        pytest.param(["docker", "stop", "c"], id="docker-stop"),
        pytest.param(["docker", "rm", "-f", "clab-x-node1"], id="docker-rm"),
        pytest.param(["/usr/local/bin/docker", "kill", "c"], id="docker-kill-by-path"),
        pytest.param(["docker", "exec", "c", "ls"], id="docker-exec"),
        pytest.param(["docker", "container", "start", "c"], id="docker-container-start"),
        pytest.param(["docker", "pull", "alpine"], id="docker-pull"),
        pytest.param(["docker", "--context", "ls", "run", "alpine"], id="docker-global-option"),
        pytest.param(["docker", "compose", "-p", "p", "-f", "s.yml", "up", "-d"], id="compose-up"),
        pytest.param(["docker", "compose", "-p", "p", "restart"], id="compose-restart"),
        pytest.param("docker compose -f stack.yml down", id="compose-down-string"),
        pytest.param(["docker-compose", "up"], id="docker-compose-v1-up"),
        pytest.param(["docker", "network", "create", "n"], id="network-create"),
        pytest.param(["docker", "network", "rm", "n"], id="network-rm"),
        pytest.param(["docker", "volume", "rm", "v"], id="volume-rm"),
        pytest.param(["docker", "system", "prune", "-f"], id="system-prune"),
        pytest.param(["containerlab", "deploy", "-t", "t.yml"], id="containerlab-deploy"),
        pytest.param(["clab", "deploy", "-t", "t.yml"], id="clab-deploy"),
        pytest.param(["containerlab", "destroy", "-t", "t.yml"], id="containerlab-destroy"),
        pytest.param(
            ["docker", "run", "--rm", "--privileged", CLAB, "containerlab", "deploy", "-t", "t"],
            id="clab-image-deploy",
        ),
        pytest.param(
            ["docker", "run", "--rm", CLAB, "containerlab", "destroy", "-t", "t"],
            id="clab-image-destroy",
        ),
        pytest.param(["sudo", "containerlab", "destroy", "-t", "t.yml"], id="sudo-containerlab"),
        pytest.param(["sudo", "-n", "docker", "run", "alpine"], id="sudo-docker-run"),
        pytest.param(["ssh", "host", "docker run -d alpine"], id="ssh-docker-run"),
        pytest.param(["ssh", "-p", "22", "host", "sudo", "docker", "rm", "c"], id="ssh-sudo-rm"),
        pytest.param(["sh", "-c", "docker compose up -d && true"], id="sh-c-compose-up"),
        pytest.param(b"docker start c", id="bytes"),
    ],
)
def test_commands_that_change_containers_fail_the_test(args, refused):
    with pytest.raises(AssertionError, match="unit test tried to run a real"):
        subprocess.run(args, executable=TRUE, check=False)
    assert len(refused) == 1


@pytest.mark.parametrize(
    "args",
    [
        ["docker", "ps", "-a", "--filter", "label=containerlab"],
        ["docker", "inspect", "c"],
        ["docker", "container", "inspect", "c"],
        ["docker", "version", "--format", "{{.Server.Version}}"],
        ["docker", "info"],
        ["docker", "--version"],
        ["docker", "compose", "-p", "p", "-f", "s.yml", "config"],
        ["docker", "compose", "-p", "p", "ps", "--format", "json"],
        ["docker", "network", "ls"],
        ["docker", "image", "inspect", CLAB],
        ["containerlab", "version"],
        ["containerlab", "inspect", "--all"],
        ["rm", "-rf", "/nonexistent-guard-test"],
        ["git", "start"],
    ],
)
def test_read_only_and_unrelated_commands_run(args, refused):
    assert subprocess.run(args, executable=TRUE, check=False).returncode == 0
    assert refused == []


def test_a_swallowed_refusal_is_still_recorded(refused):
    # CLI runners and `except Exception` blocks swallow the AssertionError, so
    # the guard keeps its own record for the teardown check.
    try:
        subprocess.run(["docker", "run", "alpine"], executable=TRUE, check=False)
    except Exception:
        pass
    assert [r.split(":")[0] for r in refused] == ["unit test tried to run a real `docker run`"]


def test_teardown_fails_the_test_when_anything_was_refused():
    from tests.unit.conftest import _fail_on_refusals

    _fail_on_refusals([])
    with pytest.raises(pytest.fail.Exception, match="`docker run`"):
        _fail_on_refusals(["unit test tried to run a real `docker run`: ['docker', 'run']"])


def test_asyncio_subprocess_is_guarded(refused):
    import asyncio

    async def launch() -> None:
        await asyncio.create_subprocess_exec("docker", "run", "alpine", executable=TRUE)

    with pytest.raises(AssertionError, match="unit test tried to run a real"):
        asyncio.run(launch())


def test_os_system_is_guarded(refused):
    with pytest.raises(AssertionError, match="unit test tried to run a real"):
        os.system(f"{TRUE} || docker run alpine")


@pytest.mark.skipif(not hasattr(os, "posix_spawn"), reason="no posix_spawn on this OS")
def test_os_posix_spawn_is_guarded(refused):
    with pytest.raises(AssertionError, match="unit test tried to run a real"):
        os.posix_spawn(TRUE, [TRUE, "docker", "run", "alpine"], dict(os.environ))
    with pytest.raises(AssertionError, match="unit test tried to run a real"):
        os.posix_spawnp("true", ["true", "docker", "run", "alpine"], dict(os.environ))


@pytest.mark.parametrize("name", ["execv", "execve", "execvp"])
def test_os_exec_is_guarded(name, refused):
    # The guard raises before the exec replaces this process.
    with pytest.raises(AssertionError, match="unit test tried to run a real"):
        if name == "execve":
            os.execve(TRUE, [TRUE, "docker", "run", "alpine"], dict(os.environ))
        else:
            getattr(os, name)(TRUE, [TRUE, "docker", "run", "alpine"])


def test_failure_names_the_verb_and_the_fake(refused):
    with pytest.raises(AssertionError) as info:
        subprocess.run(["docker", "compose", "-p", "p", "up"], executable=TRUE, check=False)
    message = str(info.value)
    assert "`docker compose up`" in message
    assert "tests/unit/fake_docker.py" in message
