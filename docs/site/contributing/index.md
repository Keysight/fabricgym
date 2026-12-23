---
nav-order: 8
nav-title: Contributing
---
# Contributing

These pages are for people who change FabricGym itself: fix a bug in a
deployer, add a field to a file format, add a seam, or change how a run is
sequenced. They describe the internals and the reasons behind them.

If you want to *use* FabricGym, start with
[Getting Started](../start/index.md). If you want to *extend* it without
touching core, write a plugin: [Plugin Seams](../seams/index.md) covers
every extension point and needs none of what follows.

## The pages

[Development Setup](setup.md)
: Clone to first green check: prerequisites, what `just init` changes on
  your machine, the commit hooks, and the everyday loop.

[Architecture](architecture.md)
: The package map, the import bands and what enforces them, how a public
  namespace is built, the registries, where each concept lives in the
  code, and the CLI's design rules.

[How a Run Works](run-lifecycle.md)
: One `fabricgym run` from the command line to the run directory, phase
  by phase, with the function that owns each phase and what fails loudly.

[Public API and Versioning](public-api.md)
: What counts as public, stability levels, `Since:` lines, the docstring
  ratchets, and checklists for adding an export, a namespace, an
  entry-point group or a CLI command.

[Stability and Releases](stability.md)
: What `stable`, `experimental` and `deprecated` promise, the file
  formats that carry their own version, and how a release is cut.

[Changing a Schema or File Format](schemas.md)
: From a Pydantic model to the committed JSON schemas and the generated
  reference pages, and what a field change does to files already on disk.

[Testing](testing.md)
: The test suites, what each needs, and how to test without a lab.

[Writing a NOS Plugin](nos-adapters.md)
: Support a new switch operating system as a `fabricgym.nos` plugin: the
  definition, the driver interface each deploy path calls, the boundary
  gates, and checklists for a new NOS and a new telemetry metric.

[Documentation](docs.md)
: How this site is built, and how to write and check a page.

[Known Limitations](limitations.md)
: What FabricGym does not do today, in one place.

[Design Notes](design/index.md)
: One page per subsystem: how it works, its invariants, the decisions
  behind it with the alternatives that were rejected, and the tests that
  pin its behaviour.

## Proposing a change

1. **Open an issue first** for anything that changes a public surface: a
   name in a `fabricgym.*` namespace, an entry-point group, a CLI command
   or option, or a file format. [Public API and Versioning](public-api.md)
   says what is public. A bug fix or an internal refactor can go straight
   to a pull request.
2. **Branch, change, test.** Add or update the test that pins the
   behaviour. A design decision that changes belongs in the subsystem's
   [design note](design/index.md), in the same pull request.
3. **Run the gates.** `just check` while you work, `just check-ci` before
   you push. CI runs the same recipes. See
   [Development Setup](setup.md#loop).
4. **Write the commit message as a conventional commit**, as the history
   does: `feat(reporting): ...`, `fix(docs-tools): ...`, `chore(release): ...`.
5. **Open the pull request** against `main`. Say what changed for a user,
   and what you ran.

FabricGym is licensed under Apache-2.0, and contributions are accepted
under the same licence.

## Working with a coding agent

The repository root holds an `AGENTS.md` written for coding agents: the
commands to run, the layout, and the mistakes that are easy to make here.
Most agents read it without being told. It is short on purpose and points
at these pages for the reasons behind each rule, so give your agent this
section of the site as well.

Three habits matter more with an agent than without one:

- **Send long command output to a file** and read the file. A truncated
  test log hides the failure that matters.
- **A commit takes minutes**, because the hooks run the type checker and
  the unit suite. Run it in the background; do not let a short timeout
  kill it part-way. [Development Setup](setup.md#hooks) lists what runs.
- **Verify against the code.** These pages are checked against the code
  when they are written, and the generated reference is built from it,
  but the code is what runs. When a page and the code disagree, the code
  is right and the page needs a fix.
