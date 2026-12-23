# Setup Components Seam

A setup component is how a plugin puts its own files in the workspace and
prepares whatever it needs before it can run. Core is the first component
and uses the same mechanism, so a plugin's files are copied, hashed and
refreshed by the same rules as the shipped fabric tree, and an upgrade or
a newly installed plugin is picked up by the next `fabricgym` command with
no step from the user. You publish one
[SetupComponent][fabricgym.installation.SetupComponent]; what it receives is
a [SetupContext][fabricgym.installation.SetupContext].

For where the files go and how the refresh treats them, see
[Configuration](../guides/configuration.md#workspace).

## What core calls, and when {#what-core-calls}

A component has up to five parts, all optional except its name:

`shipped`
: Returns the files to copy, as a mapping from a workspace-relative path to
  the source file in your package. Core copies them with the refresh rules:
  a file you ship is replaced on upgrade only while the user has not
  changed it, and a changed one is kept with the new version written beside
  it as `<name>.shipped`.

`install`
: Runs after the copy, on every install and refresh. It must be quick: it
  runs inside whichever command first noticed the plugin, which may be a
  script, a container or a child process.

`questions`
: Extra [Question][fabricgym.installation.Question]s for the interactive
  `fabricgym setup` wizard. Anything unanswered takes the question's
  default.

`check`
: Returns a list of problems, which `fabricgym setup verify` prints, such as
  a missing or stale environment.

`initialize`
: The heavy step, such as building an environment from a package index. It
  runs once, the first time the plugin is used or when `fabricgym setup`
  runs, and may take minutes. It can decline, with
  [InitializeDeclined][fabricgym.installation.InitializeDeclined], on a
  platform it does not support; the reason is recorded and shown. Any other
  exception from it during `fabricgym setup` is an error that names the
  plugin, printed on standard error with exit status 1 and no traceback,
  `Plugin acme-pairs: initialize failed: <the exception's message>`, after
  the report of the installation setup made; the other plugins are still
  initialized, and the next `setup` tries yours again. A program calling
  [setup][fabricgym.installation.setup] gets
  [PluginInitializeFailed][fabricgym.installation.PluginInitializeFailed],
  which carries that report.

When core runs them:

- **Installed with core, before `setup`.** `fabricgym setup` runs every
  component it finds, core first, then yours in name order: shipped files,
  then `install`, then `initialize`.
- **Installed later.** The next invocation of any command finds an entry
  point that is missing from the installation's tracking file, copies the
  payload, runs `install` and records the version. An upgrade of the plugin
  refreshes by the plugin's own recorded version.
- **Older than recorded.** A plugin wheel older than the version that set
  the installation up is refused, naming the plugin; an editable install
  runs and warns.
- **A failed install** is recorded as pending, printed, and retried on the
  next invocation. It does not stop commands that do not use the plugin;
  one that does fails and says why.

## No questions asked {#no-questions}

Every hook finishes with no questions asked. The context has no way to
prompt, because the automatic run happens inside some other command: a
child process, a pipe, a container. The `setup` wizard is the one place that
asks, through `questions`. What cannot be defaulted, a license server
address or a credential, is configuration and not installation: leave it to
the plugin's own preflight at run time, which reports it missing with the
command that sets it.

## Notices {#notices}

Installation work done inside another command says what it is doing first,
as a line on standard error that begins `NOTICE:`. Core emits them and
the CLI prints them, so a plugin writes none itself. With a plugin whose
display name is `pairs`:

- `NOTICE: pairs plugin not initialized, run "fabricgym setup" to initialize it`
  on any command, repeating until the heavy step is done. A plugin whose
  `initialize` declined does not repeat it.
- `NOTICE: pairs plugin initializing, this may take a while` before
  `fabricgym setup` runs `initialize`.
- `NOTICE: pairs plugin was not initialized, doing it now` before a command
  that needs the plugin runs `initialize` itself. Call
  [ensure_initialized][fabricgym.installation.ensure_initialized] at first use
  to get this behaviour.
- A refresh that changed files prints a one-line summary, and a file the
  user changed is reported as kept.

A component's `title` is the name these lines use; it defaults to the
distribution name. A program embedding FabricGym receives the same notices
through [add_sink][fabricgym.installation.add_sink].

## A minimal component

A plugin that ships one recipe into the workspace and remembers that it
ran. The hooks take a context and nothing else, so the test builds a
context itself, without a real installation:

```python
import tempfile
from pathlib import Path

from fabricgym import installation

# Stands in for the package data of acme_pairs; a real plugin points at
# files inside its own package.
RECIPES = Path(tempfile.mkdtemp()) / "recipes"
RECIPES.mkdir()
(RECIPES / "smoke.yaml").write_text("workload: pairs\n")


def shipped():
    return {f"acme/recipes/{p.name}": p for p in sorted(RECIPES.glob("*.yaml"))}


def install(ctx):
    (ctx.state_dir / "installed").write_text("yes\n")


COMPONENT = installation.SetupComponent(
    name="acme-pairs", title="pairs", shipped=shipped, install=install
)


def test_component():
    with tempfile.TemporaryDirectory() as tmp:
        ctx = installation.SetupContext(
            component=COMPONENT.name,
            bootstrap_dir=Path(tmp) / ".fabricgym",
            workspace=Path(tmp) / "workspace",
        )
        ctx.workspace.mkdir()
        ctx.copy_tree(COMPONENT.shipped())
        COMPONENT.install(ctx)
        assert (ctx.workspace / "acme/recipes/smoke.yaml").read_text() == "workload: pairs\n"
        assert list(ctx.files) == ["acme/recipes/smoke.yaml"]
        assert (ctx.state_dir / "installed").is_file()
        # A second copy changes nothing: the file is unmodified.
        assert not ctx.copy_tree(COMPONENT.shipped()).added


test_component()
```

`ctx.files` is the component's own record of the files it copied, with
their hashes; the refresh compares them to tell a file the user changed from
one it can replace. `ctx.state_dir`, `<bootstrap dir>/plugins/<name>/`, is
where the plugin keeps state files. Its settings belong in the workspace's
`config/`, like core's.

Named fabric files obey the uniqueness rule. A shipped `fabric/<kind>/<name>.yaml`
that is new to the workspace is skipped, and the refresh says which file to
rename, when a lab dir's `fabric/<kind>/` holds the same name, or when an
unrecorded file already sits at the destination. A plugin that ships outside
`fabric/`, as `acme/recipes/` does here, cannot collide.

## Register it {#register}

```toml {caption="pyproject.toml"}
[project.entry-points."fabricgym.setup"]
acme-pairs = "acme_pairs.setup:COMPONENT"
```

The value is one `SetupComponent`. Its `name` is the distribution name, whose
version core reads from the installed metadata. An entry point that fails to
load is logged and skipped with a notice, so one broken plugin never stops
the others.

## See also

- [Configuration](../guides/configuration.md), for the bootstrap directory,
  the workspace and the tracking file a component's versions are recorded in.
- [`fabricgym setup`](../cli/setup.md), which runs every component.
