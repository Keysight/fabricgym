# Contributing to FabricGym

Thanks for helping. This file is the short version. The docs site's
[Contributing](https://keysight.github.io/fabricgym/contributing/index.html)
section has the depth: [setup](https://keysight.github.io/fabricgym/contributing/setup.html),
[architecture](https://keysight.github.io/fabricgym/contributing/architecture.html),
[how a run works](https://keysight.github.io/fabricgym/contributing/run-lifecycle.html),
[public API and versioning](https://keysight.github.io/fabricgym/contributing/public-api.html),
[schemas and file formats](https://keysight.github.io/fabricgym/contributing/schemas.html),
[testing](https://keysight.github.io/fabricgym/contributing/testing.html),
[writing docs](https://keysight.github.io/fabricgym/contributing/docs.html),
[known limitations](https://keysight.github.io/fabricgym/contributing/limitations.html)
and the [design notes](https://keysight.github.io/fabricgym/contributing/design/index.html).
The same pages are in the repository under `docs/site/contributing/`.

If you want to add a workload, fabric template, impairment, methodology or
report, check the [Plugin Seams](https://keysight.github.io/fabricgym/seams/index.html)
first: most of those ship as a plugin and need no change to core.

Please report security problems privately, as [SECURITY.md](SECURITY.md)
describes, not in an issue.

## Prerequisites

| Tool | Needed for |
|---|---|
| Python 3.12 or later | everything |
| [uv](https://docs.astral.sh/uv/) | the virtual environment; every recipe runs through `uv run` |
| [just](https://just.systems/) | the task runner (`just --list`) |
| Docker with Compose V2 | the telemetry stack, containerlab, and the `test-clab` and `test-install` tiers |
| [containerlab](https://containerlab.dev/) | virtual fabrics; native, or the `ghcr.io/srl-labs/clab` image |
| Go | only to build [md2html](https://github.com/AdamF-G/md2html) for the docs gates, if no `md2html` is on `PATH` |

The unit suite needs only Python, uv and just.

## Setting up: `just init`

```bash
git clone https://github.com/keysight/fabricgym.git
cd fabricgym
just init
```

`just init` runs `setup`, `setup-hooks`, `setup-completions` and
`warm-completions`, and never prompts. What it changes:

| Change | Where |
|---|---|
| Creates `.venv/` with the `dev` group and the `analysis` and `sql` extras | the clone |
| Makes the clone a portable installation (`.fabricgym/`, with the clone as the workspace) | the clone |
| Installs pre-commit and pre-push hooks (`pre-commit install`) | the clone's `.git/hooks/` |
| Copies `post-checkout` and `post-merge` hooks that run `just setup \|\| true` after every checkout and merge | the clone's `.git/hooks/` |
| **Appends one line to `~/.zshrc` or `~/.bashrc`**: `eval "$("<clone>/bin/fabricgym" --completions)"` | your home directory |
| Writes a completion cache, `.fabricgym_comp_cache/` | the clone |

The shell rc line is the only change outside the clone. If you do not want
it, or the checkout hooks, run `just setup` instead of `just init`, and
`just setup-hooks` on its own if you want only the git hooks. Remove the rc
line by hand if you delete the clone.

## The hooks

- **On commit:** `ruff --fix` and `ruff format`. When either rewrites a
  file the commit stops; stage the change and commit again.
- **On push:** mypy, the unit suite, the schema freshness check and
  `just docs::check` (which needs `md2html`). A push takes minutes.

## The gates a pull request must pass

CI (`.github/workflows/ci.yml`) runs these, each a `just` recipe, so you
can run any of them locally:

| Check | Recipe |
|---|---|
| ruff, format, schemas, import bands, mypy | `just lint`, `just fmt-check`, `just schema-check`, `just tach`, `just typecheck` |
| shipped fabric files | `just lint-fabric` |
| unit tests on Python 3.12 and 3.13, with coverage | `just ci-test-unit` |
| integration tests | `just test-integration` |
| docs generator tests and docs gates | `just docs::test`, `just docs::check` |
| the public docs site | `just docs::site --public` |
| wheel and sdist | `uv build` |

Locally:

- `just check-quick` after each edit (lint, types, import bands).
- `just check` before each commit (adds the unit suite with coverage).
- `just check-ci` and `just docs::test` before you push, if you touched
  docs, docstrings or the public API.

The containerlab suite (`.github/workflows/clab.yml`) runs on pull
requests that touch code or tests. It is not a required check, but a
failure there is worth reading.

Send long output to a file and read the file:
`just check > /tmp/check.txt 2>&1`.

## Changing things that others depend on

- **Public API.** Every public name is exported from one namespace module
  (`fabricgym/<namespace>.py`) and listed in its `__all__`. A new or changed
  public name needs a docstring with a one-line summary and a
  `Since: vX.Y.Z` line naming the release that ships it. A new namespace,
  entry-point group or CLI command also needs an entry in
  `fabricgym/_api_meta.py`. `just docs::check` enforces all of this.
- **Models with a JSON schema.** Run `just gen-schemas` and commit the
  result; `just schema-check` fails otherwise.
- **Goldens.** Regenerate with `FABRICGYM_UPDATE_GOLDEN=1` (the failing
  test's message gives the exact command), run again without it, and
  review the diff. Say in the pull request why the golden changed.
- **Names stored in run directories** (a workload's qualified name, manifest
  fields) are hard to change: old runs keep the old name.

## Commits

[Conventional Commits](https://www.conventionalcommits.org/): `type(scope): summary`,
in the imperative, with the scope optional. Types: `feat`, `fix`,
`docs`, `test`, `refactor`, `build`, `ci`, `chore`, `style`. Refer to
earlier commits by subject or topic, not by hash: a rebase leaves a hash
pointing nowhere. For example:

```text
fix(deploy): never wait on a terminal that is not there
feat(reporting): generate(show_findings=False) leaves findings off the page
```

The body says why. A change that breaks a user, a plugin or stored runs
says so on a line of its own, `Breaking: <what to change>`, and adds an
entry to `CHANGELOG.md` under Unreleased.

## Say what you could not test

Several tiers need things a contributor may not have: Docker for
`just test-clab` and `just test-install`, and lab hardware for physical
deploys, chassis fabrics and GPU impairments. That is fine. In the pull
request, tick the tiers you ran and list the ones you could not, with the
reason. An honest "not run: no switches" is more useful than silence.

A change that only lab hardware can exercise, such as a fix to a SONiC
adapter, a physical deploy or a gNMI collector path, can still be accepted
from a contributor without a lab. Cover it with unit tests that replay
recorded device output instead of talking to a device: capture the command
output once, strip hostnames and addresses, and feed it to the code
through a fake executor. `tests/fixtures/lldp/clean-2x2/` holds captured
LLDP neighbour tables that `test_cable_discovery.py` reads, and the
adapter tests in `tests/unit/infrastructure/fabric/nos/` inline captured
SONiC and Linux output. Then say in the pull request what the tests do
not show: which devices and versions you could not run against, and what
you expect to differ on them. Before such a change is merged, a maintainer
with the hardware runs it on a lab and reports the result in the pull
request. That depends on a maintainer having the right hardware free, so
it can take time, and a change that no maintainer has the hardware to run
may wait until one does.

## Licensing of contributions

FabricGym is licensed under the [Apache License 2.0](LICENSE). Unless you
say otherwise, any contribution you submit for inclusion is licensed under
the same terms, as section 5 of the licence provides.
