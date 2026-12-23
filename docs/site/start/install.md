---
nav-order: 1
---
# Install and First Run

FabricGym installs from PyPI. The `fabricgym` command line finds its
files in a **workspace** that `fabricgym setup` creates, so it works from
any directory and needs no clone. A clone of the repository is for
contributors and works the same way, as a workspace of its own.

## Prerequisites

- Python 3.12 or later.
- [uv](https://docs.astral.sh/uv/), the package manager.
- [just](https://just.systems/), the task runner, if you work in a clone.
- Docker with the Compose **V2** plugin. The legacy `docker-compose`
  binary is rejected.
- [containerlab](https://containerlab.dev/), for virtual fabrics.
  FabricGym finds it whether it is installed natively or available as the
  `ghcr.io/srl-labs/clab` Docker image, so macOS works through the
  dockerized form.

On Ubuntu or Debian, install whichever of these you lack.

Install uv:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Install just into `/usr/local/bin`:

```bash
curl --proto '=https' --tlsv1.2 -sSf https://just.systems/install.sh \
    | sudo bash -s -- --to /usr/local/bin
```

Install Docker and add yourself to the `docker` group, then log out and
back in for the group to apply:

```bash
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker "$USER"
```

Install containerlab:

```bash
bash -c "$(curl -sL https://get.containerlab.dev)"
```

## Install

1. Install the package, with the tool that suits you. With uv:

   ```bash
   uv tool install fabricgym
   ```

   or into an environment of your own:

   ```bash
   pip install fabricgym
   ```

2. Run setup. The package carries the profiles, platforms, config templates,
   schemas, examples and the telemetry project, and `setup` copies them into
   a workspace. Run on its own, it asks where the workspace goes (default
   `~/fabricgym`), where the bootstrap directory goes (default
   `~/.fabricgym`), and about your environment, and writes your answers to
   `config/fabricgym.local.yaml` in the workspace. It then prints the
   installation it found and checks it, and reports on the environment
   (Docker, Compose, containerlab, a virtualenv). It exits non-zero when the
   installation itself is unsound; the environment check only reports.

   ```bash
   fabricgym setup
   ```

   Until you do, every other command prints
   `No FabricGym installation found` and the command to run. In a script or
   CI job, `fabricgym setup --non-interactive` takes the defaults without
   asking.

3. Check the environment and the installation. Add `--smoke-test` to
   include a real end-to-end run in the check. It prints the bootstrap
   directory and workspace it found and the path of the settings file you
   edit.

   ```bash
   fabricgym setup verify
   ```

The workspace is an ordinary directory of files: what you author goes beside
the shipped ones, and results go in `results/`. When you upgrade the package
the next command refreshes the shipped files and leaves yours alone. How the
installation is found, and what is in it, is on the
[Configuration](../guides/configuration.md) page.

### A portable install {#portable}

To keep everything in one directory, such as a lab folder you copy to
another machine or a scratch area, run setup from it with `--portable`.
Nothing is written to `~`:

```bash
mkdir lab && cd lab
fabricgym setup --portable
```

A portable install is found only when you run `fabricgym` from its
directory, or when `FABRICGYM_BOOTSTRAP_DIR` names its `.fabricgym`. Setup
prints a warning saying so, with the lines to add to your shell profile
(`--add-to-profile` adds them) if you want it found from anywhere.

### A clone {#clone}

To work on FabricGym itself, clone the repository and change into it:

```bash
git clone https://github.com/keysight/fabricgym.git fabricgym
cd fabricgym
```

One step sets the clone up. It installs the dependencies, the git hooks and
the shell completion, and creates the clone's own installation with default
settings: the clone is its own workspace (`fabricgym setup --portable`), so its
`fabric/` and `config/` are the shipped files and nothing is copied. The hooks
keep the dependencies in sync each time you pull.

```bash
just init
```

That is a working install, and any `bin/fabricgym` command now works. To check
the environment (Docker, Compose, containerlab), run the health check; it is not
a setup step:

```bash
bin/fabricgym setup verify
```

To change a setting later, run `bin/fabricgym setup`. It offers your current
answers and writes the ones you change.

`bin/fabricgym` is a thin wrapper around `uv run fabricgym` that points at
the clone's installation, so it works from any directory. Where another page
writes `bin/fabricgym`, an installed package runs the same command as
`fabricgym`.

## First run

To get a feel for the tool before authoring anything, run the smoke test. It
takes about 30 seconds: it deploys a 2-host virtual network, runs a test with
telemetry on and interprets the results. Like any run, it fails if the hosts'
interface counters were not recorded. The first run also starts the telemetry
stack and builds the image of the reader that collects those counters, so it
takes longer.

```bash
fabricgym smoke
```

Look at what the run produced, as the newest run's metrics in the
terminal:

```bash
fabricgym results latest
```

Shell completion is worth installing early:
`fabricgym setup install-completion`. The CLI warns on stderr when the
installed completion drifts from the current version; set
`FABRICGYM_DISABLE_COMPLETION_CHECK=1` to silence it.

The CLI's `--help` groups commands by journey (Setup, Run, Results,
Cleanup). A few advanced groups are hidden from the default help;
`fabricgym --help-all` (or `-H`) shows them. Every command is listed in
the [Command Line](../cli/index.md) reference.

Your own fabric starts from `fabricgym fabric init <name>`. Its scaffold
runs Linux switches on containerlab, which need no image beyond the ones
containerlab pulls. SONiC switches need an image no registry publishes,
which you load once: see [SONiC on
containerlab](../guides/fabric.md#sonic-images).

Next: [Core Concepts](concepts.md).
