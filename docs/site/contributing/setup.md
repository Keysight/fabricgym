---
nav-order: 1
---
# Development Setup

A clone becomes a working development environment with one command,
`just init`. This page says what you need first, what that command changes,
and which checks to run while you work.

## Prerequisites {#prerequisites}

| Tool | Needed for | Notes |
|---|---|---|
| Python 3.12 or later | everything | `requires-python = ">=3.12"` |
| [uv](https://docs.astral.sh/uv/) | the virtual environment and every recipe | every recipe runs through `uv run` |
| [just](https://just.systems/) | the task runner | `just --list` shows every recipe |
| Docker with the Compose **V2** plugin | the telemetry stack, the per-run collector, containerlab | the legacy `docker-compose` binary is rejected |
| [containerlab](https://containerlab.dev/) | virtual fabrics and the tests that deploy one | native, or as the `ghcr.io/srl-labs/clab` image; FabricGym detects which |
| Go | building the docs, only if `md2html` is missing | see below |

The unit suite needs only Python, uv and just. Docker and containerlab are
needed when you deploy a fabric or run the suites that do.
[Install and First Run](../start/install.md) has install commands for each.

The documentation is converted by
[md2html](https://github.com/AdamF-G/md2html). The docs recipes look for an
`md2html` at least as new as the version pinned in `docs.just`
(`md2html_version`): first on `PATH`, then in Go's bin directory. Only when
neither has one do they run `go install` for the pinned version, and only
then is Go needed.

## `just init` {#init}

```bash
git clone https://github.com/keysight/fabricgym.git
cd fabricgym
just init
```

`init` runs four recipes in order and never prompts:

```text {caption="justfile"}
init: setup setup-hooks setup-completions warm-completions
```

| Recipe | What it changes | Where |
|---|---|---|
| `setup` | Creates `.venv/` and installs the project with the `dev` group and the `analysis` and `sql` extras | the clone |
| `setup` | Makes the clone a **portable installation**: `fabricgym setup --portable --non-interactive --quiet` writes `.fabricgym/` with the clone itself as the workspace | the clone |
| `setup-hooks` | Runs `pre-commit install`, which installs the commit and push hooks, and copies `scripts/hooks/post-checkout` and `post-merge` into `.git/hooks/` | the clone's `.git/` |
| `setup-completions` | Appends one `eval "$(<clone>/bin/fabricgym --completions)"` line to `~/.zshrc` or `~/.bashrc` | **your home directory** |
| `warm-completions` | Writes `.fabricgym_comp_cache/` so the first Tab press is fast | the clone |

Things to know about those:

- **The shell rc edit is the only change outside the clone.** The line
  names the clone by absolute path. It is added once; a second `init`
  finds it and leaves the file alone. Other shells than bash and zsh are
  skipped with a message. Remove the line by hand if you delete the clone.
- **The two git hooks run `just setup` after every checkout and merge**,
  so the environment follows the branch you are on. They end in `|| true`:
  a failed sync never blocks git.
- **In a git worktree, `setup-hooks` does nothing.** It detects that
  `.git` is a file and skips, because hooks belong to the main checkout.
- **`setup` is quiet on success.** It prints only the plugins it restored
  and anything that changed, because the hooks run it.
  `bin/fabricgym setup verify` prints the full report.
- **Re-running `setup` keeps an existing installation.**

What an installation and a workspace are, and what `--portable` means, is
in [Install and First Run](../start/install.md#portable).

## `just setup` and `just setup-exact` {#setup}

`setup` syncs with `uv sync --inexact`. An exact sync, uv's default, removes
every package that is not in this project's lockfile. A plugin you installed
into the same environment with `uv pip install -e ../fabricgym-<name>` is
not in the lockfile, so an exact sync would uninstall it, and
`fabricgym run <its workload>` would report an unknown workload right after
a routine setup. `--inexact` leaves those packages alone.

`--inexact` is not enough by itself. Where a plugin pins a dependency that
core also depends on, the sync still moves that dependency to core's
version. So `setup` then runs `just plugins`, which reinstalls each plugin
that is both installed and has a sibling checkout (`../<plugin>`), restoring
its pins, and puts core's editable checkout back last. With no plugins
installed it does nothing.

| Recipe | Result |
|---|---|
| `just setup` | Dependencies synced, installed plugins kept and re-pinned, installation refreshed |
| `just setup-exact` | The environment matches this project's lockfile exactly; any plugins are gone |
| `just plugins` | Only the plugin reinstall step |

Use `setup-exact` when you want to prove something works with core alone.

Entry points (the workloads, reports and other contributions the
registries find) are read from the installed package's metadata, which
`setup` writes. After a rebase or a branch switch that adds or moves an
entry point, they still describe the commit `setup` last ran on. If a
registry looks empty or a command is missing, run `just setup` again.

## `bin/fabricgym` {#wrapper}

`bin/fabricgym` is a shell wrapper around `uv run --project <clone> fabricgym`.
Use it instead of activating the virtual environment:

- It works from any directory. When the clone is an installation it sets
  `FABRICGYM_BOOTSTRAP_DIR` to `<clone>/.fabricgym`, unless you already
  set that variable.
- With no arguments in a clone that is not set up yet, it prints
  `Run: just init` and exits 1.
- `bin/fabricgym --completions` prints the shell completion script that
  the rc line evaluates.

The console script itself is `fabricgym = "fabricgym._cli.main:main"` in
`pyproject.toml`; `python -m fabricgym` calls the same `main`. It builds the
app with only the group the command line names, so a command imports its own
group and not the others: `run` discovers every workload plugin, and
`experiment` loads reporting with scipy and pandas, about a second between
them. Top-level help, a word that names no command (click suggests the
nearest), and shell completion get the whole app. `main.app` is the whole app
too, built on first use, for tests and the docs.

## The commit hooks {#hooks}

`.pre-commit-config.yaml` installs two hook types. With `fail_fast` on, the
first failure stops the rest. On every commit:

| Hook | What it runs |
|---|---|
| `ruff` | The linter with `--fix`, on the staged files |
| `ruff-format` | The formatter, on the staged files |

On every push, the slower gates:

| Hook | What it runs |
|---|---|
| `mypy` | `mypy fabricgym/ tests/`, the whole tree |
| `unit tests` | `pytest tests/unit/ -x --no-cov`, the whole unit suite |
| `schema freshness` | Regenerates the JSON schemas and fails if the committed ones differ; see [Changing a Schema or File Format](schemas.md) |
| `docs gates` | `just docs::check`: the documentation gates and a full site build, failing on any warning |

> [!WARNING]
> A commit takes seconds, but a push takes minutes. In a script or an
> agent session, run the push in the background or with a long timeout. A
> push killed part-way through the hooks pushes nothing and leaves no
> clear message.

`ruff --fix` and `ruff-format` rewrite files. When they do, the commit
stops; stage the rewritten files and commit again.

## The everyday loop {#loop}

| Command | Runs | Use it |
|---|---|---|
| `just check-quick` | lint, type check, import bands, NOS-name gate | after each edit; seconds |
| `just check` | `check-quick` plus the unit suite with coverage (fails under 90%) | before each commit |
| `just check-ci` | lint, format check, schema freshness, fabric lint, type check, import bands, NOS-name gate, every default test suite, then `just docs::test`, `just docs::check` and `just docs::public` (which needs a venv with no plugins; see [Testing](testing.md#before-push)) | before you push |
| `just docs::check` | the documentation gates: docstrings, versions, links, a full site build | after touching a public name, a docstring or a page |

The pieces, when you want one of them:

- `just lint`, `just lint-fix`, `just fmt`, `just fmt-check`: ruff.
- `just typecheck`: mypy.
- `just tach`: the import bands; see
  [Architecture](architecture.md#bands).
- `just test-unit`, `just test-integration`, `just test-dev` (both, no
  coverage); see [Testing](testing.md).
- `just schema-check`, `just gen-schemas`: see
  [Changing a Schema or File Format](schemas.md).
- `just lint-fabric`: lints the shipped fabric files.
- One test: `uv run pytest tests/unit/path/to/test_file.py -k test_name`.

CI runs these same `just` recipes, so `just check-ci` is the local
equivalent of the pipeline.

Two habits save time:

- **Send long output to a file** and read the file:
  `just check > /tmp/check.txt 2>&1`. Piping a test run through `tail`
  hides the failure when it is not in the last lines.
- **Clear `__pycache__` after reverting a mutation.** Python decides
  whether bytecode is stale from the source file's modification time and
  size. Change a value, revert it within the same second to the same
  length, and the stale bytecode still serves the changed value, so tests
  stay red against a clean tree. Run
  `find . -name __pycache__ -prune -exec rm -rf {} +` and try again.
