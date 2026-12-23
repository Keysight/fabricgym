---
nav-order: 7
---
# Testing

How the test suites are laid out, what each one needs, and the rules a new
test follows. For installing the toolchain, see [Setup](setup.md).

## Quick start {#quick-start}

1. Install the dependencies and create the clone's installation:

   ```bash
   just setup
   ```

2. Run the quick gate: lint, type check, the module-boundary check and the
   unit suite with coverage.

   ```bash
   just check
   ```

3. Run one test while you work:

   ```bash
   uv run pytest tests/unit/path/to/test_file.py -k test_name
   ```

> [!NOTE]
> A bare `pytest` or `uv run pytest` is safe on a development machine.
> `pytest.ini` deselects the containerlab and install tiers (`-m "not
> install and not clab"`), which deploy real labs or containers; only
> their own recipes select them.

## Suites and what they need {#suites}

Test counts are approximate; `uv run pytest --collect-only -q <path>`
prints the current one.

| Path | Covers | Tests | Recipe | Needs |
|---|---|---|---|---|
| `tests/unit/` | Everything that runs in-process, one directory per package | ~5,900 | `just test-unit` | Nothing outside the venv. Dozens of tests skip without the `sql` extra ([below](#optional)) |
| `tests/integration/fabric/` | The build contract: one golden `BoundTopology` per shipped example, and the render-then-import self-consistency test | ~30 | `just test-integration` | Nothing; builds are offline |
| `tests/integration/otel/` | The per-run OpenTelemetry collector against a throwaway ClickHouse | ~35 | `just test-integration` | Docker; pulls a `clickhouse/clickhouse-server` image. Skipped when Docker is not usable |
| `tests/integration/` (top level) | Impairment crash recovery | ~10 | `just test-integration` | Nothing |
| `tests/clab/` | Deploys shipped example fabrics on real containerlab: lifecycle, addressing, BGP convergence, data plane, desired-state convergence, impairments, the live import round trip | ~13 | `just test-clab` | Privileged Docker; image pulls on first run. Fails, never skips, without Docker. Deselected everywhere else |
| `tests/install/` | Installs the built wheel and a clone into empty containers and walks through setup as a person would | ~50 | `just test-install` | Docker. Deselected everywhere else |
| `docs-tools/tests/` | The site generator, the executed documentation examples, and checks over a whole built site | ~210 | `just docs::test` | `md2html` (see [Writing Documentation](docs.md#md2html)) |

`just test-dev` runs unit and integration without coverage.
`just test-all` is the same with the coverage gate. Neither runs the
containerlab, install or docs tiers.

## Before you push {#before-push}

1. `just test-dev`: the fast pass over the three default suites.
2. `just check-ci`: lint, format check, schema check, fabric lint, type
   check, the module-boundary check, every default suite with coverage,
   then the documentation: `just docs::test` (the site generator's tests,
   where the documentation examples execute), `just docs::check` (the
   documentation gates and an internal build) and `just docs::public` (the
   public build; see [Writing Documentation](docs.md#public-gate)).

`docs::public` runs last because it refuses an environment with any plugin
installed, as CI's is not: a public site documents whatever is installed.
In a venv with plugins, `check-ci` therefore fails at that step after every
other gate has passed. To run it, use a fresh clone synced with
`just setup-exact`, which installs no plugins.

## Where a test goes {#placement}

- **`tests/unit/` mirrors the package.** A test for
  `fabricgym/_infrastructure/telemetry/gnmic.py` lives under
  `tests/unit/infrastructure/telemetry/`. Tests of a public namespace
  (`fabricgym.trials`, `fabricgym.testing`) sit at the top of `tests/unit/`.
- **A new shipped example needs a golden.** `tests/integration/fabric/`
  makes one scenario per `fabric/examples/*.yaml`; see [Goldens](#goldens).
- **A behaviour that needs a live lab is a containerlab scenario.** Add it
  to `tests/clab/scenarios.py` and give it a session fixture in
  `tests/clab/conftest.py`.
- **A change to setup, discovery or packaging** is covered in
  `tests/install/` as well as in unit tests.

Markers are declared in `pytest.ini`, and `--strict-markers` makes an
undeclared one an error.

| Marker | Meaning |
|---|---|
| `unit` | Fast, no external dependencies. Descriptive: nothing selects on it |
| `integration` | May need Docker or other services |
| `slow` | May take more than 10 seconds |
| `clab` | A containerlab deploy test. `pytest.ini` deselects it, so only `just test-clab` (which passes `-m clab`) and its CI wrapper `ci-test-clab` run them |
| `install` | An install-tier test. `pytest.ini` passes `-m "not install and not clab"`, so only `just test-install` (which passes `-m install`) and its CI wrapper `ci-test-install` run them. `tests/install/conftest.py` adds the marker to everything in that directory |
| `no_installation` | Run the test with no FabricGym installation: `FABRICGYM_BOOTSTRAP_DIR` unset, and both `HOME` and the working directory empty |

## Fixtures you get for free {#fixtures}

All of these are autouse or module-level in `tests/conftest.py` and
`tests/unit/conftest.py`; a test asks for nothing.

- **A temporary installation per test.** `FABRICGYM_BOOTSTRAP_DIR` points
  at a copy of one installation built once per session by
  `installation.setup`, with core as its only setup component. `HOME` is an
  empty directory, so no test reads or writes your profile files or
  `~/.fabricgym`. A copy is shared until a test changes it (a stat walk at
  teardown decides), then replaced.
- **`@pytest.mark.no_installation`** switches that off for a test of the
  no-installation paths.
- **A guard on commands that create or change containers** (unit suite
  only). Every `subprocess` call constructs a `Popen`, asyncio's included;
  the guard checks that constructor, and `os.system`, `os.posix_spawn` and
  `os.exec*` too, which bypass it. It fails a test whose command is any
  `docker` verb that is not read-only (`run`, `create`, `start`, `restart`,
  `stop`, `rm`, `kill`, `exec`, `pull`, `compose up|restart|down`, `network
  create|rm`, `volume rm`, `system prune`, and so on) or any `containerlab`
  verb but `version` and `inspect`, including `deploy` and `destroy`. It
  sees through `sudo`, `ssh host "..."` and `sh -c "..."`, and through the
  containerlab image's `docker run ... containerlab deploy` form.
  Read-only commands (`docker ps`, `inspect`, `version`, `info`, `compose
  config`, `compose ps`) still run. A mock that missed its target would
  otherwise deploy a lab onto, or tear down, whatever is running on your
  machine. The refusal raises where the command was launched and also
  fails the test at teardown, because a CLI runner or an `except Exception`
  in the code under test swallows the error. Fake containers with
  `tests/unit/fake_docker.py`, or patch the deployer, instead. The
  integration and containerlab tiers are not guarded; they run Docker on
  purpose.
- **Rich consoles pinned to 2000 columns.** CLI messages embed temporary
  paths longer than a terminal, so without the pin an assertion on a phrase
  passes or fails with the width of the shell that ran pytest.
- **structlog reset after every test.** CLI commands set a process-global
  level; left in place it drops the events a later `capture_logs()` asserts
  on.
- **The settings cache and the installation lookup cache are cleared**
  before each test.
- **Plugin discovery sees core alone.** `tests/conftest.py` first imports
  `tests/_core_only_entry_points.py`, which replaces
  `importlib.metadata.entry_points` and `distributions` for the session so
  that every `fabricgym.*` entry point, and every plugin distribution, other
  than core's is invisible. Workload, template, impairment, methodology,
  report, panel and source registries, and the plugin packages a run
  records, are then the same in any venv. It runs before anything imports
  `fabricgym`, because the default registries cache what they discover and
  some discovery happens at import; importing it later is an error. A test
  of discovery itself patches `entry_points` with fakes, which overrides the
  pin for that test. CLI subprocesses are not pinned.

Shared helpers you import or request:

| Helper | Where | Gives |
|---|---|---|
| `minimal_topology` | `tests/conftest.py` | A two-host `DeployedTopology` |
| `make_deployed_topology(num_hosts, name)` | `tests/conftest.py` | The same topology at any size |
| `auto_increment_timestamps` | `tests/conftest.py` | Unique run timestamps without sleeping |
| `FakeClock`, `FakeImpairment` | `tests/impairment_fakes.py` | A controllable clock and an impairment adapter with switchable failures |
| `pinned_paths`, `pin`, `library_only` | `tests/fabric_paths_helpers.py` | A synthetic fabric search path, so a test ignores any real `labs.yaml` |
| `poll_until`, `run_cli`, `docker_exec` | `tests/clab/harness.py` | Deadline polling and CLI subprocesses for the containerlab tier |
| `fake_plugin` | `tests/unit/conftest.py` | A fake `vendor.fake` workload with chart specs, registered for the test |
| Package helpers | `helpers.py` beside the tests, such as `tests/unit/cli/helpers.py` | Builders shared by the tests of one package: lab trees, deployed artifacts, platforms, fake adapters |

## Testing a plugin {#plugins}

The public [fabricgym.testing][fabricgym.testing] namespace builds run
directories without a fabric, in the layout a real run commits:

- [finished_run][fabricgym.testing.finished_run] writes a committed run:
  manifest, optional time series and CSV artifacts.
- [write_gauge][fabricgym.testing.write_gauge],
  [write_logs][fabricgym.testing.write_logs],
  [write_spans][fabricgym.testing.write_spans] and
  [write_spool][fabricgym.testing.write_spool] add OpenTelemetry tables
  through the same mapping a run's collector uses.
- [write_experiment_record][fabricgym.testing.write_experiment_record]
  writes an experiment record under a results root.
- [role_violations][fabricgym.testing.role_violations] checks a frame
  against a role's schema as a report run does.
- [T0_NS][fabricgym.testing.T0_NS] is a fixed timestamp, so a fixture's
  output does not change between runs.

Nearly every seam page under [Plugin Seams](../seams/index.md) has a
"Test it" section with a worked test. Those examples are executed by
`just docs::test`, so they stay true. Core's own tests may use the same
helpers; a test that needs one that does not exist is a reason to add it
there, not to write the manifest by hand.

## Goldens {#goldens}

Each scenario in `tests/integration/fabric/` builds one shipped example
through the real `fabricgym fabric build` and compares the result to
`golden/<name>.bound.yaml` by `semantic_hash()`: the content hash with
`name`, `binding` and `credentials` normalised out.

1. Regenerate the golden for the scenario you changed:

   ```bash
   FABRICGYM_UPDATE_GOLDEN=1 uv run pytest tests/integration/fabric/ -k <name>
   ```

2. Run it again without the variable:

   ```bash
   uv run pytest tests/integration/fabric/ -k <name>
   ```

3. Review the golden's diff. A changed golden means the build output
   changed; say why in the change.

Scope: build only. `physical-*` scenarios build offline with no layer-3
state, because adopting a live device needs hardware.

## Optional dependencies and skips {#optional}

| Missing | Effect |
|---|---|
| The `sql` extra (chDB, about 370 MB installed; `just setup` installs it, `just setup-exact` too) | Dozens of unit tests skip through `pytest.importorskip("chdb")`: the SQL workspace, its query guard, the panels that query it, and the OTel SQL reader. One integration corpus test skips too |
| The `analysis` extra | Installed by `just setup`. Tests that read frames or Parquet need it; a few skip through `importorskip`, the rest fail at import |
| Docker | `tests/integration/otel/` skips. `tests/clab/` and `tests/install/` end the session with an error, because both are opt-in and a missing prerequisite there is a mistake |
| `zsh` | Two wrapper-completion tests skip |

A change to the SQL workspace or the panels is not tested until you have
run the suite with the extra. `just setup` installs it; in an environment
synced some other way, run `uv sync --inexact --group dev --extra analysis
--extra sql`.

CI does not tolerate these skips. Its workflow sets
`FABRICGYM_TEST_FORBID_SKIPS=1`, and with it `tests/_skip_gate.py` fails
the session on any skip that is not on its allow-list: platform skips such
as the `zsh` and root-only tests, and a few named known gaps. Locally the
variable is unset and a skip stays a skip. To check a change the way CI
will, run with the variable set:

```bash
FABRICGYM_TEST_FORBID_SKIPS=1 uv run pytest tests/unit/
```

A new skip that CI should accept goes on `ALLOWED` in that file, with the
reason it cannot run there.

## The containerlab tier {#clab}

`tests/clab/` deploys shipped single-file examples from `fabric/examples/`
on real containerlab, once per session, and shares each lab across the
tests that use it.

```bash
just test-clab
```

- A single-word filter passes through: `just test-clab -k static`. For a
  multi-word `-k`, call pytest yourself, with the marker: `uv run pytest
  tests/clab/ -m clab -k "linux_bgp or roundtrip"`. Without `-m clab`,
  `pytest.ini` deselects every test in the tier.
- **Prerequisites.** A reachable Docker daemon that allows privileged
  containers. The containerlab binary is optional: the deployer falls back
  to running the `ghcr.io/srl-labs/clab` image. The first run pulls that
  image and `nicolaka/netshoot`; allow several extra minutes.
- **`env -u FORCE_COLOR just test-clab`** if your shell exports
  `FORCE_COLOR`. The harness strips it from every child environment, but
  not from pytest's own.
- **`--basetemp=<dir>`** when any other pytest runs as your user at the
  same time (another worktree, a commit hook). pytest keeps only the three
  newest `pytest-of-<user>/pytest-N` directories, so a concurrent run
  deletes this suite's sandbox and its `deployed.yaml` mid-session.
- **`FABRICGYM_CLAB_LAB_SUFFIX=<text>`** when another checkout may deploy
  the same example on the same Docker daemon. The fixture copies the spec
  with its `fabric:` name suffixed, which makes the `clab-<lab>-<node>`
  container names unique.
- **`FABRICGYM_CLAB_KEEP=1`** leaves the labs deployed and prints where the
  artifacts are. Tear down afterwards with `fabricgym cleanup fabric -t
  <deployed.yaml> --yes`.

What the tier guarantees, and a new scenario must keep:

- CLI subprocesses run from a session sandbox that is a portable
  installation of its own, so your installation and lab configuration
  cannot redirect reads or writes.
- Assertions are on the loaded `BoundTopology` and `DeployedTopology`, and
  on `docker exec` output; never on CLI stdout.
- Convergence is polled with a deadline, and a timeout reports the last
  observed state.
- Teardown always runs, after a failed deploy too. If `cleanup fabric`
  fails or no deployed artifact was written, the lab's containers are
  force-removed by containerlab's label.
- Cross-leaf ping is asserted only where routing exists
  (`containerlab-linux-bgp`), and only after BGP converges, so a failure
  separates "configuration broken" from "not converged yet".

### Tiers and the SONiC suite {#clab-sonic}

Each scenario in `tests/clab/scenarios.py` carries a tier named after the
image it needs, and each tier has its own marker:

| Tier | Image | Runs with | Marker |
|---|---|---|---|
| `linux` | `nicolaka/netshoot` (pulled) | `just test-clab` and CI | `clab` |
| `sonic` | `docker-sonic-vs:202505` | `just test-clab-sonic` | `clab_sonic` |
| `sonic-vm` | `vrnetlab/sonic_sonic-vs:202511`, plus `/dev/kvm` | `just test-clab-sonic` | `clab_sonic_vm` |

`just test-clab` and the `test:clab` CI job deselect both SONiC markers.
Neither SONiC image is on a public registry, so the SONiC tiers run by hand
on a Linux host with KVM where both images are loaded;
[The Fabric Lifecycle](../guides/fabric.md#sonic-images) says how to load
`docker-sonic-vs` and build the vrnetlab image. No CI job runs them.

```bash
just test-clab-sonic                   # both SONiC tiers
just test-clab-sonic -m clab_sonic     # docker-sonic-vs only
just test-clab-sonic -m clab_sonic_vm  # sonic-vm only
```

The suite exists to catch FabricGym changes that break how it drives
SONiC, not SONiC itself changing. Each model is used for what it is good
at:

- **`sonic` (docker-sonic-vs, kind `sonic`)** checks the containerlab path
  and the dataplane: every switch's FRR sessions Established, cross-leaf
  host ping, and deploy bandwidth at or above 0.5 Gbit/s. The image runs
  neither gNMI nor LLDP.
- **`sonic-vm` (vrnetlab SONiC VMs)** checks control plane, configuration
  and gNMI, and stands in for **physical switches**: most of FabricGym's
  SONiC code (the SONiC NOS adapter, discover, adopt, drift, teardown) runs
  only on the physical path. One VM boot serves ordered phases in
  `test_sonic_vm.py`: *A*, the containerlab path (hostnames, BGP, LLDP,
  gNMI counters through FabricGym's own collector config); *S*, switch
  reads and switch impairments on the routed fabric; *B*, the VMs adopted
  as physical switches (discover, adopt, no-op deploy, drift, repair,
  cleanup); a reset to bare switches; *C*, a physical allocate deploy. A
  phase whose predecessor did not finish fails with "precondition: …", so
  a cascade is labelled rather than avoided. `tests/clab/README.md` lists
  every check.

Before anything deploys, the session checks every selected SONiC tier: the
image tag, `/dev/kvm` for `sonic-vm` (that the device exists; the VMs run
in containers the root Docker daemon starts), and that no lab of the same
name already has containers on the host. A missing prerequisite stops the
session with `pytest.exit` naming it, never a skip. Each SONiC lab is
module-scoped, so the two never run side by side, and the suite never
starts the telemetry stack, whose ports are fixed per host.

Resources and time: four VMs at about 4 GB each; a 48-core, 62 GB host is
enough. Both tiers take about 13 minutes: 1.5 for `sonic`, 11.3 for
`sonic-vm`, of which about 6 is the VM boot.

Known limitations:

- The stand-in switches in phases B and C have no hosts, so the physical
  path's host handling, and dataplane traffic through the switches, are
  not tested there.
- Routing is pushed only by a deploy that changes something, so routing is
  checked only where a deploy pushes it.
- Throughput is checked only on `docker-sonic-vs`: `sonic-vm` carries a
  few Mbit/s of TCP.
- Peer follow-down after a `switch-link` shut and bundle rejoin are left to
  hardware: a VM's NIC keeps link when the guest shuts a port, and the
  topology has one link per leaf–spine pair.

A future vrnetlab NOS gets its own image-named tier (for example
`nxos-vm`), so `just test-clab-sonic` never picks it up.

## The install tier {#install}

`tests/install/` proves the first-run experience on a machine that has
never seen FabricGym: it installs the built wheel, types into the real
setup wizard under a pseudo-terminal, and opens real bash and zsh sessions
to check completion.

```bash
just test-install
```

A full run takes roughly 11 to 13 minutes; the session ends with an
`install tier timing` line that says where the time went. CI runs it
through `just ci-test-install` in `.github/workflows/install.yml`, a
non-required check, on changes that can affect it, nightly and on demand.

- **Route 1, the wheel** (`test_r1_*.py`): `pip install` into a fresh
  container per test; setup through the wizard, the non-interactive flags
  and the [fabricgym.installation][fabricgym.installation] API; upgrade;
  completion; no installation; plugins.
- **Route 2, a clone** (`test_r2_*.py`): the working tree cloned inside a
  container, then `just setup`. Tests in a module share one container and
  run in file order.
- **The commit under test** is your working tree: tracked and untracked,
  not-ignored files are copied out and every wheel is built from the copy.
  Nothing is written to the checkout or to your `HOME`.
- **Fake plugins** in `tests/install/fake_plugins/` stand in for real ones:
  `fabricgym-fake-plain` has no setup component, `fabricgym-fake-component`
  ships files, a wizard question and an `initialize` step, and
  `fabricgym-fake-failing` has an `initialize` that fails.
- **Caches.** The image is tagged by its Dockerfile's hash and built only
  when missing. Dependencies are downloaded once into a named volume keyed
  by the wheel's requirements, so tests install with no network.

Anti-goals. Any of these makes the tier wrong even when it is green:

- A test that touches the developer's real `HOME`, `~/.fabricgym` or
  checkout.
- A test that reaches into FabricGym's internals to set up or check state.
  Tests use what a user has: the installed command, the public API, the
  shell and the files on disk.
- An assertion that passes for the wrong reason: a hard-coded file count
  instead of one read from the installed wheel's `RECORD`, a substring a
  different message also satisfies, or "the file exists" where its content
  is the point.
- An expected behaviour copied from the current code. Expectations come
  from the documented behaviour; where the code differs, the code is fixed.

Not covered: macOS or Windows as the install target (the containers are
Linux), a Python version matrix, an install from a package index, and
embedding FabricGym inside another test framework.

## Writing good tests here {#style}

- **Assert behaviour through the public surface.** Call the CLI command,
  the public function or the model, and assert on what a caller sees. A
  test that pins a private helper's call sequence breaks on every refactor
  and catches nothing.
- **Use a real filesystem under `tmp_path`, not mocks of `Path`.** Run
  directories, fabric trees and installations are cheap to build for real.
- **Patch where the code looks the name up.** A module that does
  `from x import run` is patched at `that_module.run`, not at `x.run`.
  The container guard's failure message says this because a misplaced
  patch is how a unit test reaches a real `docker rm` or `docker run`.
- **Poll with a deadline; never sleep a fixed time.** The containerlab
  harness is the model:

  ```python {.illustrative caption="tests/clab/harness.py"}
  def poll_until(
      check: Callable[[], tuple[bool, str]],
      timeout: float,
      interval: float = 5.0,
      describe: str = "",
  ) -> None:
      deadline = time.monotonic() + timeout
      ok, detail = check()
      while not ok and time.monotonic() < deadline:
          time.sleep(interval)
          ok, detail = check()
      if not ok:
          pytest.fail(f"timed out after {timeout}s waiting for {describe}; last state:\n{detail}")
  ```

- **Share helpers through a helper module, never a test module.** A
  builder two test modules need goes in the package's `helpers.py` (or a
  fixture in a `conftest.py`); importing one test module from another runs
  its module-level code and ties the two together.
- **Use documentation addresses.** `192.0.2.x`, `198.51.100.x`,
  `203.0.113.x` and `example.com` in fixtures and examples. A public docs
  build refuses private addresses, and a fixture copied from a lab carries
  them.
- **Do not hard-code what the venv discovers.** Assert on a registry you
  built in the test, or on core's own entries.
- **Assert on the narrowest value that states the claim.** A substring
  check such as `"ACCEPTED" in text` also passes for `NOT ACCEPTED`. Make
  an `xfail` strict and show once that it flips. A mutation check is
  worth something only when it fails one named test for the reason you
  intended.
- **Before loosening a verbatim assertion, look at what it pinned.** If
  that literal was the only thing holding a real value, add a narrow
  assertion for the value, then mutate the value and confirm that exactly
  one test fails.
- **Gates that compare data do not read prose.** Schema, golden and
  docstring checks miss hand-written sentences. Remove an explanation or
  an advisory from output only when its information is still visible in
  what the user sees.
- **Coerce analysis values to native Python types before they reach a
  manifest.** `np.bool_` and `np.int64` are not JSON-serializable, and
  `sum()` over `np.bool_` gives `np.int64`. Test with `type(x) is bool`
  and a `json.dumps` round-trip, not with truthiness.
- **Say what you could not test.** Physical-switch deploys, chassis
  fabrics, GPU impairments and live adoption cannot run without lab
  hardware. Cover the logic with unit tests against recorded device
  output, and state in the change which paths were not exercised on a
  device.

## Gotchas {#gotchas}

- **Clear `__pycache__` when mutation-testing.** Python invalidates a
  `.pyc` on its source's modification time and size. A value changed and
  reverted within the same second, at the same length, leaves both
  unchanged, and the stale bytecode keeps serving the mutated value: the
  suite stays red against a clean tree.

  ```bash
  find . -name __pycache__ -prune -exec rm -rf {} +
  ```

- **Extra plugins in the venv do not change what the suite discovers.**
  The per-test installation is pinned to core's setup component, and
  in-process entry-point discovery to core's entries
  ([above](#fixtures)). A CLI subprocess still sees every installed
  package, so a test that runs `fabricgym` as a subprocess must not assert
  on what the venv discovers.
- **The coverage gate is 90 %.** `just test-unit-cov`, and so `just check`,
  fails under it. It is a floor on the whole package, not a per-module
  target.
- **mypy runs on `tests/` but does not check unannotated bodies.**
  `check_untyped_defs` is on for `fabricgym.*` only. Annotate a test helper
  if you want it checked.
- **`just` splits quoted arguments.** `just test-unit -k "a or b"` does not
  do what it reads as; call `uv run pytest` directly for a multi-word `-k`.
- **A push runs hooks that take minutes.** With the hooks installed
  (`just setup-hooks`), ruff runs on every commit, and the type check, the
  unit suite, the schema check and the documentation gates run on push. Do
  not interrupt them.
