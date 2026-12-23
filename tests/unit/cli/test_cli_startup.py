"""The CLI's entry imports only the command group the command line names.

Every `fabricgym` process pays its imports before it does anything: the studio
runs `fabric build-status` once per lab to fill in the Labs list, and that
command once paid a second of scipy, pandas and plotly for `run` and
`experiment`, which it never uses.
"""

import json
import subprocess
import sys

import pytest

pytestmark = pytest.mark.unit

HEAVY = ("scipy", "pandas", "plotly", "fabricgym._cli.run", "fabricgym._cli.experiment")
"""What a `fabric` command must not load: the `run` and `experiment` groups, and what they pull in."""


def _entry(*args: str) -> tuple[subprocess.CompletedProcess[str], set[str]]:
    """Run the CLI's entry on ``args`` in a fresh interpreter: its result, and the modules it loaded."""
    script = (
        "import json, sys\n"
        f"sys.argv = ['fabricgym', *{list(args)!r}]\n"
        "from fabricgym._cli.main import main\n"
        "code = 0\n"
        "try:\n"
        "    main()\n"
        "except SystemExit as exc:\n"
        "    code = exc.code\n"
        "print('\\nMODULES=' + json.dumps(sorted(sys.modules)), file=sys.stderr)\n"
        "sys.exit(code)\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=False
    )
    marker = proc.stderr.rindex("MODULES=")
    return proc, set(json.loads(proc.stderr[marker + len("MODULES=") :]))


def _loaded(modules: set[str], name: str) -> bool:
    return any(m == name or m.startswith(name + ".") for m in modules)


def test_a_fabric_command_loads_only_its_group():
    proc, modules = _entry("fabric", "--help")
    assert "build-status" in proc.stdout  # the group itself is all there
    assert [h for h in HEAVY if _loaded(modules, h)] == []
    # Workload plugins are discovered by `run`, which this command never reaches.
    assert not any(m.startswith("fabricgym_") for m in modules), sorted(
        m for m in modules if m.startswith("fabricgym_")
    )


def test_the_top_level_help_still_lists_every_group():
    proc, _ = _entry("--help")
    for group in ("setup", "fabric", "run", "experiment", "methodology", "results", "cleanup"):
        assert group in proc.stdout, group


def test_an_unknown_command_is_refused_with_every_command_to_suggest():
    proc, _ = _entry("fabrc")
    assert proc.returncode != 0
    assert "No such command" in proc.stderr
    assert "fabric" in proc.stderr  # click's suggestion needs the whole list
